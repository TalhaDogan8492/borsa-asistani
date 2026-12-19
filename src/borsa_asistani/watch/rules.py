"""Gün içi düşüş kuralları (saf hesap).

Eşikler hissenin kendi günlük oynaklığıyla (σ: son 60 günlük getirinin standart sapması)
ölçeklenir; %3'lük bir düşüş sakin bir hissede olağandışı, oynak bir hissede sıradandır.

- **gün:** önceki kapanışa göre en az 2σ (ve en az %3) düşüş
- **hız:** son 60 dakikanın en yüksek fiyatına göre en az 1,25σ (ve en az %2) düşüş
- **devam:** o gün zaten uyarı verilmişse yalnızca fiyat son uyarının gün eşiğinin yarısı
  kadar daha altına inerse. Aynı düşüş böylece bir kez haber verilir.

Eşikler isabete bakılarak değil, uyarı sayısına bakılarak seçildi (10 hissede ayda ~8-20
uyarı). Geçmişteki isabete göre ayarlamayın: aynı dönemde yeniden denemek, tesadüfen iyi
görünen bir eşiği seçmek olur.
"""

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

import pandas as pd

DAY_SIGMA, DAY_FLOOR = 2.0, 0.03
FAST_SIGMA, FAST_FLOOR = 1.25, 0.02
FAST_WINDOW = timedelta(minutes=60)
#: Yeni uyarı için son uyarı fiyatının altına inilmesi gereken pay (gün eşiğinin oranı)
STEP_SHARE = 0.5
#: Oynaklığın hesaplandığı gün sayısı, en az gereken gün ve yetmezse varsayılan
SIGMA_DAYS, SIGMA_MIN_DAYS, DEFAULT_SIGMA = 60, 40, 0.025

DAY, FAST, FURTHER = "gün", "hız", "devam"


@dataclass(frozen=True, slots=True)
class Drop:
    """Kurala takılan düşüş; oranlar negatiftir."""

    rule: str
    #: Fiyatın alındığı mumun başlangıcı
    time: datetime
    price: float
    #: Önceki kapanışa göre değişim
    change: float
    #: Kuralın ölçtüğü düşüş (gün: `change`, hız: son 60 dk, devam: son uyarıdan beri)
    drop: float
    #: Kuralın bu hissedeki eşiği (pozitif oran)
    limit: float


def daily_sigma(closes: pd.Series) -> float:
    """Günlük kapanışlardan (eskiden yeniye) oynaklık; veri azsa varsayılan."""
    returns = closes.iloc[-(SIGMA_DAYS + 1) :].pct_change().dropna()
    if len(returns) < SIGMA_MIN_DAYS:
        return DEFAULT_SIGMA
    sigma = float(returns.std())
    return sigma if math.isfinite(sigma) and sigma > 0 else DEFAULT_SIGMA


def detect(
    closes: pd.Series, reference: float, sigma: float, last_alert: float | None = None
) -> Drop | None:
    """Günün son fiyatı bir kurala takılıyorsa düşüş, yoksa None.

    `closes` yalnızca o günün mumlarıdır; `reference` önceki kapanış (temettü ve bölünme
    düzeltilmiş), `last_alert` aynı gün verilmiş son uyarının fiyatıdır.
    """
    if closes.empty:
        return None
    time, price = closes.index[-1].to_pydatetime(), float(closes.iloc[-1])
    change = price / reference - 1
    day_limit = max(DAY_FLOOR, DAY_SIGMA * sigma)
    if last_alert is not None:
        step, further = day_limit * STEP_SHARE, price / last_alert - 1
        return Drop(FURTHER, time, price, change, further, step) if further <= -step else None
    if change <= -day_limit:
        return Drop(DAY, time, price, change, change, day_limit)
    fast_limit = max(FAST_FLOOR, FAST_SIGMA * sigma)
    fast = price / float(closes[closes.index >= closes.index[-1] - FAST_WINDOW].max()) - 1
    if fast <= -fast_limit:
        return Drop(FAST, time, price, change, fast, fast_limit)
    return None
