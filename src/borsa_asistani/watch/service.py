"""Gün içi kontrol: izlenecek hisseleri bulur, fiyatlarına bakar, uyarıları kaydeder.

İzlenenler: strateji portföylerindeki ve süresi dolmamış önerilerdeki hisseler. Sanal
cüzdan alış ve satışları akşam işlediği için, o günün açılışında alınmış sayılacak
hisseler de izlenir; açılışta satılmış sayılacaklar izlenmez.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from borsa_asistani.core.config import Settings
from borsa_asistani.core.logger import get_logger
from borsa_asistani.core.markets import Market, spec
from borsa_asistani.data.intraday import BAR, Intraday, IntradaySource
from borsa_asistani.forecast.records import due_date
from borsa_asistani.portfolio.db import OrderSide, Portfolio, PriceAlert
from borsa_asistani.portfolio.manager import list_portfolios
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.watch.rules import SIGMA_DAYS, Drop, daily_sigma, detect

log = get_logger(__name__)

#: Seans bittikten sonra da bu kadar süre bakılır (BIST verisi ~15 dk gecikmeli)
AFTER_CLOSE = timedelta(minutes=20)
#: Son fiyat bundan eskiyse veri gelmiyor sayılır
MAX_DATA_AGE = timedelta(minutes=45)
#: Uyarının sonucuna bakılan süre (işlem günü)
OUTCOME_SESSIONS = 5
#: BIST'te günlük sınır %10'dur; daha büyük düşüş ancak bildirilmemiş bölünme ya da bozuk
#: veri olabilir
BIST_LIMIT = 0.11


@dataclass(frozen=True, slots=True)
class Holding:
    """Hissenin bulunduğu bir portföy."""

    portfolio: str
    #: Alış fiyatı; bugün açılışta alındıysa (akşam işlenecek) henüz None
    entry_price: float | None


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Bir piyasanın bir kontrolünün özeti."""

    market: Market
    at: datetime
    #: İzlenen hisse sayısı
    watched: int = 0
    alerts: list[PriceAlert] = field(default_factory=list)
    #: En yeni fiyatın mum başlangıcı
    data_time: datetime | None = None
    #: Bugünkü fiyatı alınamayan hisseler
    missing: list[str] = field(default_factory=list)
    #: Fiyatı inandırıcı olmadığı için atlananlar (ör. bildirilmemiş bölünme)
    suspicious: list[str] = field(default_factory=list)
    #: İzlemenin çalışmadığını gösteren sorun
    problem: str | None = None


def is_watch_time(market: Market, now: datetime) -> bool:
    """Seans açık mı (gecikmeli verinin de gelmesi için kapanıştan biraz sonrasına kadar)?"""
    calendar = spec(market).calendar
    local = calendar.to_local(now)
    day = local.date()
    if not calendar.is_trading_day(day):
        return False
    opening = datetime.combine(day, calendar.session_open, tzinfo=calendar.tz)
    closing = datetime.combine(day, calendar.session_close(day), tzinfo=calendar.tz)
    return opening <= local <= closing + AFTER_CLOSE


def _holdings(portfolio: Portfolio, today: date) -> Iterable[tuple[str, Holding]]:
    # Bekleyen emirler, son işlenen günden sonraki ilk açılışta gerçekleşir
    opened = portfolio.last_session is not None and portfolio.last_session < today
    pending = portfolio.pending_orders if opened else []
    sold = {o.symbol for o in pending if o.side == OrderSide.SELL}
    for position in portfolio.positions:
        if position.symbol not in sold:
            yield position.symbol, Holding(portfolio.name, position.entry_price)
    for order in pending:
        if order.side == OrderSide.BUY:
            yield order.symbol, Holding(portfolio.name, None)


def watched(db: Session, market: Market, today: date) -> dict[str, list[Holding]]:
    """Bugün izlenecek hisseler ve bulundukları portföyler."""
    result: dict[str, list[Holding]] = {}
    for portfolio in list_portfolios(db, market, include_recommendations=True):
        for symbol, holding in _holdings(portfolio, today):
            result.setdefault(symbol, []).append(holding)
    return dict(sorted(result.items()))


@dataclass(frozen=True, slots=True)
class _Reference:
    """Önceki kapanış: düzeltilmiş değeri ve depodaki hali."""

    close: float
    base_close: float | None
    sigma: float


def _reference(
    store: BarStore, folder: Market, symbol: str, intraday: Intraday, day: date, previous: date
) -> _Reference | None:
    """Günün düşüşünün ölçüleceği önceki kapanış.

    Öncelik depodaki (kapanış seansı dahil) resmî kapanıştadır. Depo geride kaldıysa gün içi
    verideki önceki günün son fiyatı kullanılır. O gün temettü ödendiyse veya bölünme
    olduysa önceki kapanış ona göre düşürülür. `folder` depodaki klasördür (endeks için
    `Market.INDEX`).
    """
    stored = store.read(folder, symbol, end=previous)
    sigma = daily_sigma(stored["close"].iloc[-(SIGMA_DAYS + 1) :])
    split, dividend = intraday.splits.get(day, 1.0), intraday.dividends.get(day, 0.0)
    base = None
    if not stored.empty and stored["date"].iloc[-1].date() == previous:
        base = float(stored["close"].iloc[-1])
        close = base / split
    else:
        earlier = intraday.on(previous)
        if earlier.empty or split != 1.0:  # gün içi geçmişin düzeltilip düzeltilmediği belirsiz
            return None
        close = float(earlier.iloc[-1])
    close -= dividend
    return _Reference(close, base, sigma) if close > 0 else None


def _last_alert(db: Session, market: Market, symbol: str, day: date) -> PriceAlert | None:
    return db.scalar(
        select(PriceAlert)
        .where(
            PriceAlert.market == market.value, PriceAlert.symbol == symbol, PriceAlert.day == day
        )
        .order_by(PriceAlert.step.desc())
        .limit(1)
    )


def _data_problem(
    market: Market, newest: datetime | None, all_missing: bool, now: datetime
) -> str | None:
    """Seans sürerken fiyatlar gelmiyorsa açıklaması."""
    calendar = spec(market).calendar
    local = calendar.to_local(now)
    opening = datetime.combine(local.date(), calendar.session_open, tzinfo=calendar.tz)
    fresh_until = max(opening, newest + BAR) if newest is not None else opening
    age = local - fresh_until
    if all_missing and local - opening > MAX_DATA_AGE:
        return "izlenen hisselerin hiçbirinin fiyatı alınamıyor"
    if age <= MAX_DATA_AGE:
        return None
    return f"{int(age.total_seconds() // 60)} dakikadır yeni fiyat gelmiyor"


def check(
    db: Session,
    store: BarStore,
    settings: Settings,
    source: IntradaySource,
    market: Market,
    now: datetime,
    save: bool = True,
) -> CheckResult:
    """Piyasanın izlenen hisselerine bir kez bakar; yeni uyarıları kaydeder.

    `save=False`: deneme; uyarılar döner ama kaydedilmez.
    """
    calendar = spec(market).calendar
    day = calendar.to_local(now).date()
    previous = calendar.previous_trading_day(day)
    symbols = list(watched(db, market, day))
    if not symbols:
        return CheckResult(market, now)

    benchmark = settings.market_config(market).benchmark
    prices = source.fetch([*symbols, benchmark], market)
    index_change = newest = None
    if benchmark in prices:
        today = prices[benchmark].on(day)
        if not today.empty:
            newest = today.index[-1].to_pydatetime()
        reference = _reference(store, Market.INDEX, benchmark, prices[benchmark], day, previous)
        if not today.empty and reference is not None:
            index_change = float(today.iloc[-1]) / reference.close - 1

    alerts, missing, suspicious = [], [], []
    for symbol in symbols:
        intraday = prices.get(symbol)
        today = intraday.on(day) if intraday is not None else None
        if today is None or today.empty:
            missing.append(symbol)
            continue
        seen = today.index[-1].to_pydatetime()
        newest = seen if newest is None else max(newest, seen)
        reference = _reference(store, market, symbol, intraday, day, previous)
        if reference is None:
            missing.append(symbol)
            continue
        last = _last_alert(db, market, symbol, day)
        drop = detect(today, reference.close, reference.sigma, last.price if last else None)
        if drop is None:
            continue
        if market is Market.BIST and drop.change < -BIST_LIMIT:
            log.warning(
                "%s: gün içi değişim %.1f%% günlük sınırı aşıyor (bölünme veya bozuk veri "
                "olabilir); uyarı verilmedi",
                symbol,
                drop.change * 100,
            )
            suspicious.append(symbol)
            continue
        step = last.step + 1 if last else 1
        alert = _alert(market, symbol, day, previous, step, drop, index_change, reference, now)
        if save and not _save(db, alert):
            continue
        alerts.append(alert)

    return CheckResult(
        market=market,
        at=now,
        watched=len(symbols),
        alerts=alerts,
        data_time=newest,
        missing=missing,
        suspicious=suspicious,
        problem=_data_problem(market, newest, len(missing) == len(symbols), now),
    )


def _alert(
    market: Market,
    symbol: str,
    day: date,
    previous: date,
    step: int,
    drop: Drop,
    index_change: float | None,
    reference: _Reference,
    now: datetime,
) -> PriceAlert:
    return PriceAlert(
        market=market.value,
        symbol=symbol,
        day=day,
        step=step,
        rule=drop.rule,
        price=drop.price,
        change=drop.change,
        drop=drop.drop,
        index_change=index_change,
        base_day=previous if reference.base_close is not None else None,
        base_close=reference.base_close,
        data_time=drop.time.astimezone(UTC),
        created_at=now.astimezone(UTC),
        due=due_date(spec(market).calendar, day, OUTCOME_SESSIONS),
    )


def _save(db: Session, alert: PriceAlert) -> bool:
    db.add(alert)
    try:
        db.commit()
    except IntegrityError:  # aynı anda başka bir süreç vermiş
        db.rollback()
        return False
    return True


def unsent_alerts(db: Session, market: Market, now: datetime) -> list[PriceAlert]:
    """Bugünün gönderilmemiş uyarıları (eski günlerinki artık gönderilmez)."""
    day = spec(market).calendar.to_local(now).date()
    query = select(PriceAlert).where(
        PriceAlert.market == market.value, PriceAlert.day == day, PriceAlert.sent_at.is_(None)
    )
    return list(db.scalars(query.order_by(PriceAlert.id)))


def mark_sent(db: Session, alerts: Iterable[PriceAlert], now: datetime) -> None:
    for alert in alerts:
        alert.sent_at = now.astimezone(UTC)
    db.commit()
