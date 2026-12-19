"""Önerinin hazırlanması, sanal portföy olarak kaydı ve sonuçları.

Öneri, trend stratejisinin son kapanıştaki sinyalleri ve sanal cüzdanla aynı risk
kurallarıyla (`trading.planning`) üretilir. Tahmin modelleri başarı ölçütünü
geçmediği için kullanılmaz (bkz. `forecast`). Trend stratejisinin süre kavramı yoktur:
süre hisse seçimini değiştirmez, yalnızca önerinin ne kadar izleneceğini belirler.

Her öneri `oneri-N` adlı bir sanal portföy açar ve günlük döngüde işlenir. Alışlar,
önerinin verildiği andan SONRAKİ ilk açılışta gerçekleşir: seans sürerken istenen bir
öneri o günün geçmiş açılışından alınmış sayılmaz.
"""

from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

import pandas as pd
from sqlalchemy.orm import Session

from borsa_asistani.core.config import Settings
from borsa_asistani.core.logger import get_logger
from borsa_asistani.core.markets import Market, MarketSpec, spec
from borsa_asistani.forecast.features import horizon_days
from borsa_asistani.forecast.records import due_date
from borsa_asistani.portfolio.db import Order, OrderSide, Portfolio, Recommendation, Snapshot
from borsa_asistani.portfolio.manager import (
    MarketData,
    create_portfolio,
    get_portfolio,
    list_recommendations,
)
from borsa_asistani.portfolio.stats import PortfolioStats, portfolio_stats
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.storage.instruments import load_sectors
from borsa_asistani.strategies import TrendFollowing
from borsa_asistani.trading.execution import Costs, buy_cost, buy_price, shares_for
from borsa_asistani.trading.planning import plan_orders
from borsa_asistani.trading.risk import RiskConfig, position_budget

log = get_logger(__name__)

#: Sanal cüzdanın varsayılanlarıyla aynı: 10 pozisyon, sektör başına 3, stop yok
RISK = RiskConfig(max_positions=10, stop_atr=None, max_per_sector=3)
#: Veri bundan çok işlem günü eskiyse öneri verilmez
MAX_STALE_SESSIONS = 3
#: Sinyaller için okunan geçmiş: 200 günlük ortalamaya bol bol yeter (~290 işlem günü)
LOOKBACK = timedelta(days=430)
#: Sinyal günü aranırken bakılan son gün sayısı
_RECENT_DAYS = 10


@dataclass(frozen=True, slots=True)
class TrendRecord:
    """Trend stratejisinin 2020'den beri endekse karşı sonucu (maliyetler sonrası)."""

    period: str
    trend_yearly: float
    trend_sharpe: float
    trend_drawdown: float
    index_yearly: float
    index_sharpe: float
    index_drawdown: float


#: 10 pozisyon, sektör sınırı 3, `forecast.features.eligibility` kuralıyla ölçüldü (Aralık
#: 2026). Sabit yazılır, çünkü `/oner` her istekte 7 yıllık backtest çalıştıramaz; trend
#: stratejisi veya risk kuralları değişirse yeniden ölçülüp güncellenmelidir.
TREND_RECORDS = {
    Market.BIST: TrendRecord("2020 – Aralık 2026", 0.381, 1.18, -0.426, 0.377, 1.30, -0.318),
    Market.US: TrendRecord("2020 – Aralık 2026", 0.198, 0.73, -0.312, 0.114, 0.64, -0.341),
}


@dataclass(frozen=True, slots=True)
class ReplayRecord:
    """Geçmişte ayda iki kez aynı öneri verilseydi sonuç ne olurdu (bkz. README)."""

    count: int
    #: Endeksi geçen önerilerin oranı ve endeksle ortalama getiri farkı
    beat_share: float
    mean_excess: float


#: 2020 – Aralık 2026, her ayın 1'i ve 15'i akşamı, 100.000 TL/USD; bu modüldeki kod ve
#: günlük döngüyle, maliyetler sonrası. `TREND_RECORDS` gibi elle güncellenir. Backtest'ten
#: ayrıdır: öneri süreyle sınırlıdır ve satılanın yerine yenisini almaz. Fiyat adımı
#: yuvarlaması kapalı ölçülür (`Costs(use_ticks=False)`): bölünme düzeltmeli eski fiyatlar
#: birkaç kuruşa iner ve yuvarlama, o gün ödenmemiş bir maliyet ekler.
REPLAY_RECORDS = {
    (Market.BIST, "1h"): ReplayRecord(167, 0.40, -0.0086),
    (Market.BIST, "1a"): ReplayRecord(166, 0.50, 0.0014),
    (Market.BIST, "3a"): ReplayRecord(162, 0.54, 0.0223),
    (Market.US, "1h"): ReplayRecord(167, 0.48, -0.0017),
    (Market.US, "1a"): ReplayRecord(166, 0.52, 0.0028),
    (Market.US, "3a"): ReplayRecord(162, 0.48, 0.0164),
}


class RecommendationError(ValueError):
    """Öneri verilemiyor; mesajı kullanıcıya gösterilir."""


@dataclass(frozen=True, slots=True)
class Pick:
    symbol: str
    sector: str | None
    #: Sinyal günündeki kapanış
    close: float
    #: Bu kapanışa göre alınabilecek miktar ve tutarı (gerçeği ertesi açılış belirler)
    shares: int
    amount: float
    budget: float
    #: Son ~6 aylık (126 işlem günü) getiri: sıralama puanı
    momentum: float


@dataclass(frozen=True, slots=True)
class Advice:
    """Hazırlanmış öneri; `name` sanal portföyün adıdır (kaydedilmediyse None)."""

    market: Market
    amount: float
    horizon: str
    signal_day: date
    start: date
    #: Alışların yapılacağı açılış
    entry: date
    due: date
    picks: list[Pick]
    #: Sıralamada yeri olan ama bir birimi bile hisse başı paya sığmayan hisseler
    too_expensive: list[str] = field(default_factory=list)
    #: Sinyal gününden sonra kesinleşmiş ama depoda olmayan gün sayısı
    stale_sessions: int = 0
    risk: RiskConfig = RISK
    name: str | None = None
    #: Aynı öneri daha önce verilmişti; yeni portföy açılmadı
    repeated: bool = False

    @property
    def info(self) -> MarketSpec:
        return spec(self.market)

    @property
    def leftover(self) -> float:
        return self.amount - sum(p.amount for p in self.picks)


def signal_day(data: MarketData, until: date) -> date | None:
    """Hisselerin çoğunun verisinin olduğu, `until`'i geçmeyen son gün.

    Güncelleme yarıda kesildiyse birkaç hissenin verisi daha yeni olabilir; sıralama
    yalnızca onların arasından yapılmasın diye o güne bakılmaz.
    """
    counts: Counter[pd.Timestamp] = Counter()
    for bars in data.bars.values():
        counts.update(bars.index[bars.index <= pd.Timestamp(until)][-_RECENT_DAYS:])
    if not counts:
        return None
    recent = sorted(counts)[-_RECENT_DAYS:]
    enough = max(counts[day] for day in recent) / 2
    return max(day for day in recent if counts[day] >= enough).date()


def build(
    store: BarStore,
    settings: Settings,
    market: Market,
    amount: float,
    horizon: str,
    now: datetime | None = None,
) -> Advice:
    """Öneriyi hazırlar (kaydetmez)."""
    info = spec(market)
    calendar = info.calendar
    strategy = TrendFollowing()
    until = calendar.last_completed_session(now)
    data = MarketData(store, market, strategy, RISK, start=until - LOOKBACK)
    day = signal_day(data, until)
    if day is None:
        raise RecommendationError(f"{info.title} için kayıtlı fiyat verisi yok.")
    stale = len(calendar.trading_days(day, until)) - 1
    if stale > MAX_STALE_SESSIONS:
        raise RecommendationError(
            f"{info.title} verisi {stale} işlem günü geride (son gün {day:%d.%m.%Y}); "
            "eski veriyle öneri verilmiyor. Günlük güncelleme çalışmıyor olabilir."
        )

    config = settings.market_config(market)
    costs = Costs(config.commission_rate, config.slippage, use_ticks=True, market=market)
    budget = position_budget(amount, RISK)
    signals, sizes = {}, {}
    for symbol in data.bars:
        close, signal = data.close_on(symbol, day), data.signal_on(symbol, day)
        if close is None or signal is None:
            continue
        signals[symbol] = signal
        price = buy_price(close, costs)
        sizes[symbol] = (close, price, shares_for(budget, budget, price, costs))

    sectors = load_sectors(settings.data_dir, market)
    affordable = {s: signal for s, signal in signals.items() if sizes[s][2] >= 1}
    plan = plan_orders([], affordable, amount, RISK, sectors)
    unlimited = plan_orders([], signals, amount, RISK, sectors)

    picks = []
    for order in plan.buys:
        close, price, shares = sizes[order.symbol]
        picks.append(
            Pick(
                symbol=order.symbol,
                sector=sectors.get(order.symbol),
                close=close,
                shares=shares,
                amount=buy_cost(shares, price, costs),
                budget=order.budget,
                momentum=signals[order.symbol].score,
            )
        )
    start = calendar.last_opened_session(now)
    return Advice(
        market=market,
        amount=amount,
        horizon=horizon,
        signal_day=day,
        start=start,
        entry=due_date(calendar, start, 1),
        due=due_date(calendar, start, horizon_days(horizon)),
        picks=picks,
        too_expensive=[o.symbol for o in unlimited.buys if sizes[o.symbol][2] < 1],
        stale_sessions=stale,
    )


def _same(db: Session, advice: Advice) -> Recommendation | None:
    """Aynı tutar, süre ve veriyle verilmiş, hâlâ izlenen öneri."""
    for item in list_recommendations(db, advice.market, open_only=True):
        if (
            item.horizon == advice.horizon
            and item.start == advice.start
            and item.signal_day == advice.signal_day
            and item.portfolio.initial_cash == advice.amount
        ):
            return item
    return None


def _next_name(db: Session) -> str:
    items = list_recommendations(db)
    number = (items[-1].id if items else 0) + 1
    while get_portfolio(db, f"oneri-{number}") is not None:
        number += 1
    return f"oneri-{number}"


def save(db: Session, settings: Settings, advice: Advice) -> Portfolio:
    """Öneriyi sanal portföy olarak açar; alış emirleri sonraki açılışı bekler."""
    config = settings.market_config(advice.market)
    portfolio = create_portfolio(
        db,
        _next_name(db),
        TrendFollowing.name,
        advice.amount,
        advice.risk,
        config.commission_rate,
        config.slippage,
        market=advice.market,
        commit=False,  # portföy, önerisi ve emirleri olmadan hiç görünmesin
    )
    portfolio.recommendation = Recommendation(
        horizon=advice.horizon,
        signal_day=advice.signal_day,
        start=advice.start,
        due=advice.due,
    )
    portfolio.first_session = portfolio.last_session = advice.start
    portfolio.snapshots.append(
        Snapshot(
            day=advice.start, cash=advice.amount, invested=0.0, equity=advice.amount, positions=0
        )
    )
    for pick in advice.picks:
        portfolio.orders.append(
            Order(
                symbol=pick.symbol,
                side=OrderSide.BUY,
                reason="sinyal",
                plan_date=advice.signal_day,
                budget=pick.budget,
            )
        )
    db.commit()
    log.info(
        "Öneri kaydedildi: %s (%s, %s, %d hisse)",
        portfolio.name,
        advice.market,
        advice.horizon,
        len(advice.picks),
    )
    return portfolio


def recommend(
    db: Session,
    store: BarStore,
    settings: Settings,
    market: Market,
    amount: float,
    horizon: str,
    now: datetime | None = None,
) -> Advice:
    """Öneriyi hazırlar ve izlemeye alır.

    Alınacak hisse yoksa portföy açılmaz. Aynı istek aynı veriyle tekrarlanırsa
    (ör. mesaj iki kez gönderildi) eski öneri geri verilir; aksi halde isabet oranı
    aynı öneriyi birden çok kez sayardı.
    """
    advice = build(store, settings, market, amount, horizon, now)
    if not advice.picks:
        return advice
    existing = _same(db, advice)
    if existing is not None:
        return replace(advice, name=existing.portfolio.name, repeated=True)
    return replace(advice, name=save(db, settings, advice).name)


# --- sonuçlar -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Outcome:
    """Bir önerinin şu ana (bittiyse süre sonuna) kadarki sonucu."""

    recommendation: Recommendation
    stats: PortfolioStats
    benchmark: str

    @property
    def portfolio(self) -> Portfolio:
        return self.recommendation.portfolio

    @property
    def finished(self) -> bool:
        return self.recommendation.closed is not None

    @property
    def started(self) -> bool:
        """Alışların yapıldığı gün işlendi mi?"""
        return self.stats.sessions > 1


@dataclass(frozen=True, slots=True)
class HitRate:
    """Süresi dolan önerilerin toplu sonucu."""

    count: int
    profitable: int
    mean_return: float
    #: Endeksle karşılaştırılabilenler
    compared: int
    beat_benchmark: int
    mean_excess: float | None


def outcomes(db: Session, store: BarStore, settings: Settings) -> list[Outcome]:
    """Bütün önerilerin sonuçları (eskiden yeniye)."""
    benchmarks: dict[str, tuple[str, pd.DataFrame]] = {}
    result = []
    for item in list_recommendations(db):
        market = item.portfolio.market
        if market not in benchmarks:
            name = settings.market_config(Market(market)).benchmark
            benchmarks[market] = (name, store.read(Market.INDEX, name))
        name, bars = benchmarks[market]
        result.append(Outcome(item, portfolio_stats(item.portfolio, bars), name))
    return result


def hit_rate(items: list[Outcome]) -> HitRate | None:
    """İsabet: süresi dolan önerilerin kaçı kazandı, kaçı kendi endeksini geçti."""
    done = [o.stats for o in items if o.finished]
    if not done:
        return None
    excess = [s.excess_return for s in done if s.excess_return is not None]
    return HitRate(
        count=len(done),
        profitable=sum(s.total_return > 0 for s in done),
        mean_return=sum(s.total_return for s in done) / len(done),
        compared=len(excess),
        beat_benchmark=sum(e > 0 for e in excess),
        mean_excess=sum(excess) / len(excess) if excess else None,
    )
