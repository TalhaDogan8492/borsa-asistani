"""Portföy düzeyinde, günlük backtest motoru.

Akış (her işlem günü için), sanal cüzdanla birebir aynı:
1. Açılış: Dünkü kapanışta planlanan emirler uygulanır; önce satışlar, sonra
   alışlar (boş yer ve nakit yettiği kadar).
2. Gün içi: Stop seviyesine değen pozisyonlar satılır.
3. Kapanış: Portföy değerlenir; stratejinin bugünkü sinyalleri ve risk
   kurallarıyla yarının emirleri planlanır (bkz. `trading.planning`).

Gerçekçilik için:
- Komisyon alışta ve satışta ayrı ayrı kesilir.
- Kayma (slippage): alış açılışın biraz üstünden, satış biraz altından gerçekleşir.
  Alış-satış makası (spread) ve fiyat adımının maliyeti bu orana dahildir.
  Fiyatlar BIST fiyat adımına YUVARLANMAZ: geçmiş fiyatlar bölünme/bedelsiz için
  geriye doğru düzeltildiğinden eski yıllarda çok küçüktür (ör. 0,45 TL). O tarihte
  gerçek fiyat çok daha yüksekti; düzeltilmiş fiyata 0,01 TL adım uygulamak her
  işleme %1-2'lik sahte bir maliyet ekler. Adım kuralları canlı (düzeltilmemiş)
  fiyatlarla çalışan sanal cüzdanda uygulanır.
- O gün işlem görmeyen (veri yok) ya da gün boyu tek fiyattan kilitli kalan
  (en yüksek = en düşük; tavan/taban kilidi) hissede işlem yapılmaz.
- Açığa satış yoktur (yalnızca alış yönlü).
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from borsa_asistani.analysis.indicators import atr as atr_indicator
from borsa_asistani.core.markets import Market, spec
from borsa_asistani.strategies.base import Strategy
from borsa_asistani.trading.execution import (
    Costs,
    buy_cost,
    buy_price,
    sell_price,
    sell_proceeds,
    shares_for,
    stop_reference,
)
from borsa_asistani.trading.planning import Plan, Signal, plan_orders
from borsa_asistani.trading.risk import RiskConfig, stop_price


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    initial_cash: float = 100_000.0
    #: Alış ve satışta ayrı ayrı uygulanan komisyon oranı (BSMV dahil), ör. 0.0015 = binde 1,5
    commission_rate: float = 0.0015
    #: Açılış fiyatına göre aleyhimize kayma oranı, ör. 0.001 = binde 1
    slippage: float = 0.001
    start: date | None = None
    end: date | None = None
    risk: RiskConfig = field(default_factory=RiskConfig)
    #: Hisselerin piyasası (para birimi ve raporlama için)
    market: Market = Market.BIST

    def __post_init__(self) -> None:
        if self.initial_cash <= 0:
            raise ValueError("Başlangıç nakdi pozitif olmalı")
        if not (0 <= self.commission_rate < 0.1 and 0 <= self.slippage < 0.1):
            raise ValueError("Komisyon ve kayma oranları 0 ile 0.1 arasında olmalı")
        spec(self.market)  # hisse piyasası mı?

    @property
    def costs(self) -> Costs:
        return Costs(self.commission_rate, self.slippage, use_ticks=False, market=self.market)

    @property
    def currency(self) -> str:
        return spec(self.market).currency

    @property
    def unit(self) -> str:
        return spec(self.market).unit


@dataclass(frozen=True, slots=True)
class Trade:
    symbol: str
    entry_date: date
    entry_price: float
    exit_date: date | None  # None: pozisyon hâlâ açık
    exit_price: float  # açıksa son kapanış
    shares: int
    pnl: float  # komisyonlar düşülmüş net kâr/zarar (piyasanın para biriminde)
    return_pct: float  # komisyonlar dahil net getiri
    days: int  # pozisyonda geçen işlem günü
    reason: str | None = None  # "sinyal", "stop" veya açıksa None


@dataclass
class BacktestResult:
    strategy: str
    params: dict[str, object]
    config: BacktestConfig
    symbols: list[str]
    #: Günlük portföy değeri (piyasanın para biriminde)
    equity: pd.Series
    #: Günlük yatırımda olan oran (0-1)
    exposure: pd.Series
    trades: list[Trade] = field(default_factory=list)
    #: Kıyaslama endeksi, portföyle aynı başlangıç değerine ölçeklenmiş
    benchmark: pd.Series | None = None
    benchmark_name: str | None = None
    #: Endekse giriş gününden önce alınmasına izin verilmeyen hisse sayısı
    entry_limited: int = 0

    @property
    def closed_trades(self) -> list[Trade]:
        return [t for t in self.trades if t.exit_date is not None]

    @property
    def open_trades(self) -> list[Trade]:
        return [t for t in self.trades if t.exit_date is None]


@dataclass
class _Position:
    shares: int
    entry_index: int
    entry_price: float
    cost: float  # alış komisyonu dahil ödenen toplam
    stop: float | None


def _panel(frames: dict[str, pd.DataFrame], column: str, dates: pd.DatetimeIndex) -> np.ndarray:
    return np.column_stack(
        [frames[s].set_index("date")[column].reindex(dates).to_numpy() for s in frames]
    )


def run_backtest(
    strategy: Strategy,
    universe: dict[str, pd.DataFrame],
    config: BacktestConfig | None = None,
    benchmark: pd.DataFrame | None = None,
    benchmark_name: str | None = None,
    sectors: Mapping[str, str] | None = None,
    entry_dates: Mapping[str, date] | None = None,
    eligible: pd.DataFrame | None = None,
) -> BacktestResult:
    """Stratejiyi hisse evreni üzerinde dener.

    Args:
        strategy: Denenecek strateji.
        universe: Hisse kodu -> standart fiyat tablosu. Sinyallerin ısınması için
            `config.start`'tan önceki geçmiş de verilmelidir (ör. SMA200 için 200 gün).
        config: Maliyetler, nakit, tarih aralığı, risk kuralları.
        benchmark: Kıyaslama serisinin fiyat tablosu (ör. XU100, SPY).
        sectors: Hisse -> sektör (sektör sınırı için).
        entry_dates: Hisse -> takip edilen endekse giriş günü. Hisse bu günden önce
            alınmaz. Bugünkü endeks listesi geçmişe uygulandığında, büyük yükselişinden
            SONRA endekse giren hisseler (ör. ABD'de PLTR, SMCI) aksi halde geçmişte
            seçilebilir görünür; bu, sonuçları gerçek dışı iyileştirir.
        eligible: (gün × hisse) tablosu; False olan günlerde hisse yeni alınmaz (elde
            olan tutulmaya devam eder). Endekse giriş günü bilinmeyen piyasada "o gün
            endekste olabilir miydi" yaklaşımı için (bkz. `forecast.features.eligibility`).
    """
    config = config or BacktestConfig()
    risk, costs = config.risk, config.costs
    frames = {s: b for s, b in sorted(universe.items()) if not b.empty}
    if not frames:
        raise ValueError("Backtest için veri yok")
    symbols = list(frames)

    all_dates = pd.DatetimeIndex(sorted(set().union(*(set(b["date"]) for b in frames.values()))))
    if config.end is not None:
        all_dates = all_dates[all_dates <= pd.Timestamp(config.end)]
    start_index = (
        int(all_dates.searchsorted(pd.Timestamp(config.start))) if config.start is not None else 1
    )
    start_index = max(start_index, 1)  # ilk gün için "dünkü plan" gerekir
    if start_index >= len(all_dates):
        raise ValueError("Seçilen tarih aralığında işlem günü yok")

    opens = _panel(frames, "open", all_dates)
    highs = _panel(frames, "high", all_dates)
    lows = _panel(frames, "low", all_dates)
    # Kapanış: işlem görmeyen günlerde son bilinen fiyatla değerlenir
    closes = pd.DataFrame(_panel(frames, "close", all_dates)).ffill().to_numpy()
    sig_frames = {s: f.set_index("date") for s, f in strategy.universe_signals(frames).items()}
    holds = (
        pd.DataFrame({s: sig_frames[s]["hold"].astype(float).reindex(all_dates) for s in symbols})
        .ffill()
        .fillna(0.0)
        .to_numpy()
        .astype(bool)
    )
    scores = np.column_stack(
        [sig_frames[s]["score"].reindex(all_dates).to_numpy(dtype="float64") for s in symbols]
    )
    atrs = np.column_stack(
        [
            atr_indicator(frames[s], risk.atr_period)
            .set_axis(frames[s]["date"])
            .reindex(all_dates)
            .ffill()
            .to_numpy()
            for s in symbols
        ]
    )
    tradable = ~np.isnan(opens) & ~np.isnan(highs) & ~np.isnan(lows) & (highs != lows)
    column = {s: c for c, s in enumerate(symbols)}
    limited = 0
    for symbol, entry in (entry_dates or {}).items():
        if symbol not in column:
            continue
        cut = int(all_dates.searchsorted(pd.Timestamp(entry)))
        if cut > start_index - 1:  # dönem içinde (veya sonrasında) girmiş
            limited += 1
        holds[:cut, column[symbol]] = False
        scores[:cut, column[symbol]] = np.nan

    if eligible is not None:
        allowed = (
            eligible.reindex(index=all_dates, columns=symbols).fillna(False).to_numpy(dtype=bool)
        )
        scores[~allowed] = np.nan

    cash = config.initial_cash
    positions: dict[int, _Position] = {}
    trades: list[Trade] = []
    cooldown_until: dict[int, int] = {}
    equity_values: list[float] = []
    exposure_values: list[float] = []

    def close_position(col: int, i: int, price: float, reason: str) -> None:
        nonlocal cash
        pos = positions.pop(col)
        proceeds = sell_proceeds(pos.shares, price, costs)
        cash += proceeds
        trades.append(
            Trade(
                symbol=symbols[col],
                entry_date=all_dates[pos.entry_index].date(),
                entry_price=pos.entry_price,
                exit_date=all_dates[i].date(),
                exit_price=price,
                shares=pos.shares,
                pnl=proceeds - pos.cost,
                return_pct=proceeds / pos.cost - 1,
                days=i - pos.entry_index,
                reason=reason,
            )
        )

    def make_plan(i: int, equity: float) -> Plan:
        signals = {
            symbols[c]: Signal(bool(holds[i, c]), float(scores[i, c]))
            for c in np.flatnonzero(holds[i])
        }
        for c in positions:
            signals.setdefault(symbols[c], Signal(bool(holds[i, c]), float(scores[i, c])))
        blocked = {symbols[c] for c, until in cooldown_until.items() if until > i}
        held = [symbols[c] for c in positions]
        return plan_orders(held, signals, equity, risk, sectors, blocked)

    plan = make_plan(start_index - 1, config.initial_cash)

    for i in range(start_index, len(all_dates)):
        # 1) Açılış: dünün planı
        for symbol in plan.sells:
            col = column[symbol]
            if col in positions and tradable[i, col]:
                close_position(col, i, sell_price(opens[i, col], costs), "sinyal")
        for order in plan.buys:
            if len(positions) >= risk.max_positions:
                break
            col = column[order.symbol]
            if col in positions or not tradable[i, col]:
                continue
            price = buy_price(opens[i, col], costs)
            shares = shares_for(order.budget, cash, price, costs)
            if shares < 1:
                continue
            cost = buy_cost(shares, price, costs)
            cash -= cost
            positions[col] = _Position(
                shares, i, price, cost, stop_price(price, atrs[i - 1, col], risk)
            )

        # 2) Gün içi: stoplar
        for col in [c for c, p in positions.items() if p.stop is not None and tradable[i, c]]:
            pos = positions[col]
            ref = stop_reference(opens[i, col], lows[i, col], pos.stop, pos.entry_index == i)
            if ref is not None:
                close_position(col, i, sell_price(ref, costs), "stop")
                # Stop gününden sonraki `cooldown_days` işlem günü boyunca alınmaz
                cooldown_until[col] = i + risk.cooldown_days

        # 3) Kapanış: değerleme ve yarının planı
        invested = sum(p.shares * closes[i, c] for c, p in positions.items())
        equity = cash + invested
        equity_values.append(equity)
        exposure_values.append(invested / equity if equity > 0 else 0.0)
        plan = make_plan(i, equity)

    last = len(all_dates) - 1
    for col, pos in positions.items():
        value = pos.shares * closes[last, col]
        trades.append(
            Trade(
                symbol=symbols[col],
                entry_date=all_dates[pos.entry_index].date(),
                entry_price=pos.entry_price,
                exit_date=None,
                exit_price=float(closes[last, col]),
                shares=pos.shares,
                pnl=value - pos.cost,
                return_pct=value / pos.cost - 1,
                days=last - pos.entry_index,
            )
        )

    dates = all_dates[start_index:]
    equity_series = pd.Series(equity_values, index=dates, name="equity")
    bench = None
    if benchmark is not None and not benchmark.empty:
        series = benchmark.set_index("date")["close"].reindex(dates).ffill().dropna()
        if not series.empty:
            bench = series / series.iloc[0] * config.initial_cash
            bench.name = benchmark_name or "benchmark"

    return BacktestResult(
        strategy=strategy.name,
        params=strategy.params,
        config=config,
        symbols=symbols,
        equity=equity_series,
        exposure=pd.Series(exposure_values, index=dates, name="exposure"),
        trades=sorted(trades, key=lambda t: (t.entry_date, t.symbol)),
        benchmark=bench,
        benchmark_name=benchmark_name,
        entry_limited=limited,
    )
