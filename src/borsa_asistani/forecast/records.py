"""Tahmin kaydı: her gün yapılan tahminler saklanır, süresi dolunca puanlanır.

Kayıt, modelin gerçekten görmediği günlerdeki isabetin tek dürüst ölçüsüdür: deneme
(walk-forward) geçmişi taklit eder, kayıt ise geleceği bekler. Başarı ölçütünü geçmeyen
modellerin tahminleri de kaydedilir (`approved=False`); kullanılmazlar ama isabetleri
ölçülür.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from borsa_asistani.core.clock import TradingCalendar
from borsa_asistani.core.markets import Market, spec
from borsa_asistani.forecast.features import HORIZONS
from borsa_asistani.forecast.validation import MIN_PROBABILITY, auc_score
from borsa_asistani.portfolio.db import Prediction
from borsa_asistani.storage.bars import BarStore


def due_date(calendar: TradingCalendar, day: date, days: int) -> date:
    """`day`'den sonraki `days`'inci işlem günü."""
    candidates = calendar.trading_days(day + timedelta(days=1), day + timedelta(days=days * 2 + 20))
    return candidates[days - 1]


def record(
    db: Session,
    market: Market,
    predictions: pd.DataFrame,
    approved: dict[str, bool],
    model_until: dict[str, date],
) -> int:
    """Tahminleri (`symbol`, `horizon`, `date`, `olasilik`, `alt`, `orta`, `ust`) kaydeder.

    Aynı hisse/süre/gün için kayıt varsa dokunulmaz (ilk tahmin geçerlidir). Eklenen
    satır sayısını döndürür.
    """
    if predictions.empty:
        return 0
    calendar = spec(market).calendar
    days = {pd.Timestamp(d).date() for d in predictions["date"]}
    existing = {
        tuple(row)
        for row in db.execute(
            select(Prediction.symbol, Prediction.horizon, Prediction.day).where(
                Prediction.market == market.value, Prediction.day.in_(days)
            )
        )
    }
    added = 0
    for row in predictions.itertuples(index=False):
        day = pd.Timestamp(row.date).date()
        if (row.symbol, row.horizon, day) in existing:
            continue
        db.add(
            Prediction(
                market=market.value,
                symbol=row.symbol,
                horizon=row.horizon,
                day=day,
                due=due_date(calendar, day, HORIZONS[row.horizon]),
                probability=float(row.olasilik),
                low=float(row.alt),
                mid=float(row.orta),
                high=float(row.ust),
                approved=bool(approved.get(row.horizon, False)),
                model_until=model_until[row.horizon],
            )
        )
        added += 1
    db.commit()
    return added


def _close_on(bars: pd.DataFrame, day: date) -> float | None:
    """`day` veya öncesindeki son kapanış."""
    upto = bars[bars["date"] <= pd.Timestamp(day)]
    return float(upto["close"].iloc[-1]) if not upto.empty else None


def score(db: Session, store: BarStore, market: Market, benchmark: str) -> int:
    """Süresi dolmuş ve verisi gelmiş tahminlere gerçekleşen sonucu yazar."""
    bench = store.read(Market.INDEX, benchmark)
    if bench.empty:
        return 0
    last = bench["date"].iloc[-1].date()
    pending = db.scalars(
        select(Prediction).where(
            Prediction.market == market.value,
            Prediction.scored_at.is_(None),
            Prediction.due <= last,
        )
    ).all()
    cache: dict[str, pd.DataFrame] = {}
    scored = 0
    now = datetime.now(UTC)
    for item in pending:
        bars = cache.setdefault(item.symbol, store.read(market, item.symbol))
        if bars.empty or bars["date"].iloc[-1].date() < item.due:
            continue
        values = [
            _close_on(bars, item.day),
            _close_on(bars, item.due),
            _close_on(bench, item.day),
            _close_on(bench, item.due),
        ]
        if any(v is None for v in values):
            continue
        start, end, bench_start, bench_end = values
        item.realized = end / start - 1
        item.excess = (1 + item.realized) / (bench_end / bench_start) - 1
        item.scored_at = now
        scored += 1
    db.commit()
    return scored


@dataclass(frozen=True, slots=True)
class LiveAccuracy:
    horizon: str
    approved: bool | None
    scored: int
    pending: int
    #: Olasılık %50'nin üstündeyken endeksi geçme oranı ve tüm tahminlerdeki oran
    hit_rate: float
    base_rate: float
    #: Sıralama gücü (0,5 = yazı-tura)
    auc: float
    #: Gerçekleşen getirinin tahmin aralığında kalma oranı (hedef ~%80)
    coverage: float
    first_day: date | None = None
    last_day: date | None = None


def live_accuracy(db: Session, market: Market) -> list[LiveAccuracy]:
    """Her süre için kayıtlı tahminlerin şimdiye kadarki isabeti."""
    out = []
    for horizon in HORIZONS:
        rows = db.execute(
            select(
                Prediction.probability,
                Prediction.low,
                Prediction.high,
                Prediction.realized,
                Prediction.excess,
                Prediction.approved,
                Prediction.day,
            ).where(Prediction.market == market.value, Prediction.horizon == horizon)
        ).all()
        if not rows:
            continue
        frame = pd.DataFrame(
            rows, columns=["prob", "low", "high", "realized", "excess", "approved", "day"]
        )
        done = frame.dropna(subset=["realized", "excess"])
        won = (done["excess"] > 0).to_numpy()
        confident = (done["prob"] > MIN_PROBABILITY).to_numpy()
        latest = frame.sort_values("day").iloc[-1]
        out.append(
            LiveAccuracy(
                horizon=horizon,
                approved=bool(latest["approved"]),
                scored=len(done),
                pending=len(frame) - len(done),
                hit_rate=float(won[confident].mean()) if confident.any() else math.nan,
                base_rate=float(won.mean()) if len(done) else math.nan,
                auc=auc_score(done["prob"].to_numpy(), won) if len(done) else math.nan,
                coverage=float(
                    ((done["realized"] >= done["low"]) & (done["realized"] <= done["high"])).mean()
                )
                if len(done)
                else math.nan,
                first_day=frame["day"].min(),
                last_day=frame["day"].max(),
            )
        )
    return out


def latest_for(db: Session, market: Market, symbol: str) -> list[Prediction]:
    """Hissenin her süre için en son tahmini (süre sırasıyla)."""
    out = []
    for horizon in HORIZONS:
        day = db.scalar(
            select(func.max(Prediction.day)).where(
                Prediction.market == market.value,
                Prediction.symbol == symbol,
                Prediction.horizon == horizon,
            )
        )
        if day is None:
            continue
        item = db.scalar(
            select(Prediction).where(
                Prediction.market == market.value,
                Prediction.symbol == symbol,
                Prediction.horizon == horizon,
                Prediction.day == day,
            )
        )
        if item is not None:
            out.append(item)
    return out


def top_predictions(
    db: Session, market: Market, horizon: str, limit: int = 10
) -> Sequence[Prediction]:
    """Son tahmin gününde olasılığı en yüksek hisseler."""
    day = db.scalar(
        select(func.max(Prediction.day)).where(
            Prediction.market == market.value, Prediction.horizon == horizon
        )
    )
    if day is None:
        return []
    return db.scalars(
        select(Prediction)
        .where(
            Prediction.market == market.value,
            Prediction.horizon == horizon,
            Prediction.day == day,
        )
        .order_by(Prediction.probability.desc(), Prediction.symbol)
        .limit(limit)
    ).all()
