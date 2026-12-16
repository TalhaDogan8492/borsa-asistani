""" "Neden hareket etti?" sorusunun yanıtı: etken katkıları, olaylar ve makro bağlam.

Telegram (`/neden`), web paneli (hisse sayfasındaki "Etkenler") ve komut satırı
(`borsa neden`) aynı `explain()` sonucunu kullanır. Hesap `analysis/factors.py`'de;
burada yalnızca veri depodan okunur ve parçalar birleştirilir.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from borsa_asistani.analysis import factors as fa
from borsa_asistani.core.markets import Market, spec
from borsa_asistani.data.events import EARNINGS, Event, get_events, session_of
from borsa_asistani.data.factors import FACTORS, MARKET_FACTORS
from borsa_asistani.data.macro import MacroValue, load_macro
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.storage.instruments import load_sectors

#: Olağandışı getiri, günlük artık oynaklığın bu katını aşarsa "önemli" sayılır
SIGNIFICANT_SIGMA = 2.0
#: Analiz için okunan geçmiş (takvim günü; tahmin dönemi + en uzun pencere + pay)
LOOKBACK_DAYS = 560

EventFetcher = Callable[[Path, Market, str], list[Event]]


@dataclass(frozen=True, slots=True)
class EventImpact:
    event: Event
    #: Olayın fiyata yansıdığı işlem günü
    session: date
    #: O günkü olağandışı (etkenlerle açıklanamayan) getiri; model yoksa None
    abnormal: float | None
    significant: bool


@dataclass(frozen=True, slots=True)
class EarningsReaction:
    """Geçmiş bilanço günlerinde hissenin olağandışı hareketi."""

    #: Bilanço günlerinde ortalama mutlak olağandışı getiri
    average: float
    #: Sıradan bir günde beklenen ortalama mutlak olağandışı getiri
    normal: float
    count: int


@dataclass
class Explanation:
    symbol: str
    market: Market
    sector: str | None
    benchmark: str
    last_close: float
    model: fa.FactorModel | None
    attributions: dict[str, fa.Attribution] = field(default_factory=dict)
    #: En uzun penceredeki olaylar (yeniden eskiye)
    events: list[EventImpact] = field(default_factory=list)
    #: Gelecekteki ilk bilanço günü
    next_earnings: Event | None = None
    earnings: EarningsReaction | None = None
    macro: list[MacroValue] = field(default_factory=list)
    #: Model kurulamadıysa nedeni
    note: str = ""


def _close(bars: pd.DataFrame) -> pd.Series:
    return bars.set_index("date")["close"]


def default_events(data_dir: Path, market: Market, symbol: str) -> list[Event]:
    """Olaylar: kayıt eskiyse kaynaktan (KAP, Yahoo) yenilenir."""
    return get_events(data_dir, market, symbol)


def _impacts(
    events: list[Event], model: fa.FactorModel | None, market: Market, start: date, end: date
) -> list[EventImpact]:
    calendar = spec(market).calendar
    result = []
    for event in events:
        if "beklenen" in event.title:
            continue  # gerçekleşmemiş bilanço
        session = session_of(event.moment, calendar)
        if not start <= session <= end:
            continue
        abnormal = None
        significant = False
        if model is not None:
            value = model.residuals.get(pd.Timestamp(session))
            if value is not None and not np.isnan(value):
                abnormal = float(np.expm1(value))
                significant = abs(value) >= SIGNIFICANT_SIGMA * model.residual_vol
        result.append(EventImpact(event, session, abnormal, significant))
    return sorted(result, key=lambda i: i.event.moment, reverse=True)


def _earnings_reaction(
    events: list[Event], model: fa.FactorModel, market: Market
) -> EarningsReaction | None:
    calendar = spec(market).calendar
    sessions = {
        session_of(e.moment, calendar)
        for e in events
        if e.kind == EARNINGS and "beklenen" not in e.title
    }
    values = [
        abs(float(model.residuals[pd.Timestamp(s)]))
        for s in sessions
        if pd.Timestamp(s) in model.residuals.index
    ]
    if len(values) < 2:
        return None
    # normal dağılımda ortalama mutlak sapma = σ·√(2/π)
    return EarningsReaction(
        average=float(np.expm1(np.mean(values))),
        normal=float(np.expm1(model.residual_vol * np.sqrt(2 / np.pi))),
        count=len(values),
    )


def explain(
    store: BarStore,
    data_dir: Path,
    symbol: str,
    market: Market,
    benchmark: str,
    fetch_events: EventFetcher | None = default_events,
    now: Callable[[], datetime] = datetime.now,
) -> Explanation | None:
    """Hissenin son hareketlerinin açıklaması; hissenin verisi yoksa None.

    `fetch_events=None` ise olaylara bakılmaz (ağa çıkılmaz).
    """
    bars = store.read(market, symbol)
    if bars.empty:
        return None
    end = bars["date"].iloc[-1].date()
    start = end - timedelta(days=LOOKBACK_DAYS)
    stock = _close(bars[bars["date"] >= pd.Timestamp(start)])

    sectors = load_sectors(data_dir, market)
    sector = sectors.get(symbol)
    result = Explanation(symbol, market, sector, benchmark, float(stock.iloc[-1]), None)
    result.macro = load_macro(data_dir, market)

    index_bars = store.read(Market.INDEX, benchmark, start=start)
    if index_bars.empty:
        result.note = f"Kıyaslama ({benchmark}) verisi yok: borsa data update"
        return _with_events(result, fetch_events, data_dir, now)

    market_input = fa.FactorInput(fa.MARKET, f"Piyasa ({benchmark})", _close(index_bars))
    peers = {}
    if sector:
        for other, other_sector in sectors.items():
            if other != symbol and other_sector == sector and store.exists(market, other):
                peers[other] = _close(store.read(market, other, start=start))
    sector_series = fa.sector_close(peers, pd.DatetimeIndex(stock.index)) if peers else None
    inputs = []
    for key in MARKET_FACTORS.get(market, ()):
        factor_bars = store.read(Market.FACTOR, key, start=start - timedelta(days=10))
        if not factor_bars.empty:
            info = FACTORS[key]
            inputs.append(fa.FactorInput(key, info.title, _close(factor_bars), info.kind))

    returns = fa.build_returns(stock, market_input, inputs, sector_series)
    titles = {fa.MARKET: market_input.title, **{i.key: i.title for i in inputs}}
    if sector_series is not None:
        titles[fa.SECTOR] = f"Sektör ({sector})"
    model = fa.fit(returns, titles)
    result.model = model
    if model is None:
        result.note = (
            f"Model için en az {fa.MIN_OBSERVATIONS} işlem günü ortak veri gerekiyor "
            "(yeni hisse ya da eksik kıyaslama/etken verisi)."
        )
    else:
        for window in fa.WINDOWS:
            attribution = fa.attribute(returns, model, window)
            if attribution is not None:
                result.attributions[window] = attribution
    return _with_events(result, fetch_events, data_dir, now)


def _with_events(
    result: Explanation, fetch_events: EventFetcher | None, data_dir: Path, now: Callable
) -> Explanation:
    if fetch_events is None:
        return result
    events = fetch_events(data_dir, result.market, result.symbol)
    longest = result.attributions.get("3a") or next(reversed(result.attributions.values()), None)
    if longest is not None:
        start, end = longest.start, longest.end
    else:
        end = now().date()
        start = end - timedelta(days=90)
    result.events = _impacts(events, result.model, result.market, start, end)
    current = now()
    upcoming = [e for e in events if e.kind == EARNINGS and e.moment > current]
    result.next_earnings = min(upcoming, key=lambda e: e.moment) if upcoming else None
    if result.model is not None:
        result.earnings = _earnings_reaction(events, result.model, result.market)
    return result
