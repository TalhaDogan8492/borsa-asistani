"""Uyarıların isabeti: uyarıdan sonra hisse gerçekten düştü mü?

Ölçüt (geçmiş denemesinin sonucu görülmeden belirlendi): uyarıdan 5 işlem günü sonraki
kapanış uyarı fiyatının **altındaysa** isabet, değilse yanlış alarmdır. Yani soru şudur:
"uyarı geldiği anda satan, bir hafta bekleyenden iyi mi yaptı?" Ek olarak aynı günün
kapanışına da bakılır.

- Hisse başına günde yalnızca ilk uyarı sayılır; "devam" uyarıları aynı düşüşün parçasıdır.
- Oran tek başına bir şey söylemez: hisseler sıradan haftaların da yarısına yakınını düşüşle
  kapatır. Bu yüzden aynı hisselerin son bir yıldaki bütün 5 günlük dönemlerinde düşüş oranı
  da (`baseline`) hesaplanır; uyarı ancak bunun belirgin üstündeyse bilgi taşıyordur.
"""

from collections.abc import Sequence
from dataclasses import dataclass

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from borsa_asistani.core.markets import Market
from borsa_asistani.portfolio.db import PriceAlert
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.watch.service import OUTCOME_SESSIONS

#: Sıradan dönemlerin sayıldığı geçmiş (işlem günü)
BASELINE_DAYS = 250


@dataclass(frozen=True, slots=True)
class PastAccuracy:
    """Aynı kurallar geçmişte uygulansaydı (bkz. README)."""

    count: int
    hit_share: float
    baseline: float
    mean_after: float


#: Ocak 2024 – Aralık 2026, saatlik fiyatlarla, o gün trend stratejisinin tutacağı hisselerde.
#: Elle güncellenir: `watch.rules` değişirse yeniden ölçülmelidir.
PAST_ACCURACY = {
    Market.BIST: PastAccuracy(1190, 0.520, 0.493, 0.0010),
    Market.US: PastAccuracy(6656, 0.454, 0.475, 0.0056),
}


@dataclass(frozen=True, slots=True)
class AlertAccuracy:
    """Sonucu belli olan uyarıların özeti (oranlar 0-1)."""

    count: int
    #: 5 işlem günü sonra uyarı fiyatının altında kapatanlar (isabet)
    hits: int
    mean_after: float
    #: Aynı gün uyarı fiyatının altında kapatanların oranı
    day_share: float
    #: Aynı hisselerin sıradan 5 günlük dönemlerinde düşüş oranı
    baseline: float | None

    @property
    def hit_share(self) -> float:
        return self.hits / self.count

    @property
    def false_share(self) -> float:
        return 1 - self.hit_share


def score_alerts(db: Session, store: BarStore, market: Market) -> int:
    """Sonucu kesinleşen uyarıları günlük kapanışlarla puanlar; tamamlananların sayısı."""
    query = select(PriceAlert).where(
        PriceAlert.market == market.value, PriceAlert.after_due.is_(None)
    )
    scored = 0
    cache: dict[str, pd.Series] = {}
    for alert in db.scalars(query):
        if alert.symbol not in cache:
            bars = store.read(market, alert.symbol)
            cache[alert.symbol] = bars.set_index("date")["close"]
        closes = cache[alert.symbol]
        price = alert.price * _adjustment(alert, closes)
        day, due = pd.Timestamp(alert.day), pd.Timestamp(alert.due)
        if alert.after_day is None and day in closes.index:
            alert.after_day = float(closes[day]) / price - 1
        # Son gün işlem görmediyse ondan önceki son kapanış geçerlidir
        later = closes[(closes.index > day) & (closes.index <= due)]
        if not later.empty and closes.index[-1] >= due:
            alert.after_due = float(later.iloc[-1]) / price - 1
            scored += 1
    db.commit()
    return scored


def _adjustment(alert: PriceAlert, closes: pd.Series) -> float:
    """Uyarıdan sonra kaynak geçmişi düzelttiyse (bölünme) uyarı fiyatının çarpanı."""
    key = pd.Timestamp(alert.base_day) if alert.base_day is not None else None
    if key is None or not alert.base_close or key not in closes.index:
        return 1.0
    return float(closes[key]) / alert.base_close


def recent_alerts(db: Session, limit: int = 10) -> list[PriceAlert]:
    """Son uyarılar (yeniden eskiye), bütün piyasalardan."""
    return list(db.scalars(select(PriceAlert).order_by(PriceAlert.id.desc()).limit(limit)))


def accuracy(db: Session, store: BarStore, market: Market) -> AlertAccuracy | None:
    """Piyasanın sonucu belli olan uyarılarının isabeti; yoksa None."""
    alerts = list(
        db.scalars(
            select(PriceAlert).where(
                PriceAlert.market == market.value,
                PriceAlert.step == 1,
                PriceAlert.after_due.is_not(None),
            )
        )
    )
    return summarize(alerts, {a.symbol: store.read(market, a.symbol)["close"] for a in alerts})


def summarize(alerts: Sequence[PriceAlert], closes: dict[str, pd.Series]) -> AlertAccuracy | None:
    if not alerts:
        return None
    shares = {symbol: ordinary_share(series) for symbol, series in closes.items()}
    known = [shares[a.symbol] for a in alerts if shares.get(a.symbol) is not None]
    days = [a.after_day for a in alerts if a.after_day is not None]
    return AlertAccuracy(
        count=len(alerts),
        hits=sum(a.after_due < 0 for a in alerts),
        mean_after=sum(a.after_due for a in alerts) / len(alerts),
        day_share=sum(d < 0 for d in days) / len(days) if days else 0.0,
        baseline=sum(known) / len(known) if known else None,
    )


def ordinary_share(closes: pd.Series) -> float | None:
    """Son bir yılın bütün 5 günlük dönemlerinde hissenin düştüğü dönemlerin oranı."""
    recent = closes.iloc[-(BASELINE_DAYS + OUTCOME_SESSIONS) :]
    changes = recent.pct_change(OUTCOME_SESSIONS).dropna()
    return float((changes < 0).mean()) if len(changes) else None
