"""Risk kuralları.

- **Pozisyon büyüklüğü:** Her yeni pozisyona portföy değerinin `1 / max_positions`
  kadarı ayrılır (eşit ağırlık).
- **En fazla pozisyon:** Aynı anda en çok `max_positions` hisse tutulur.
- **Stop-loss:** Alış fiyatının `stop_atr × ATR` kadar altına zarar kes seviyesi
  konur. ATR hissenin oynaklığıdır; oynak hissede stop daha geniş olur.
- **Sektör sınırı:** Aynı sektörden en çok `max_per_sector` hisse tutulur
  (sektörü bilinmeyen hisseler bu sınıra takılmaz).
- **Bekleme süresi:** Stop ile çıkılan hisseye `cooldown_days` işlem günü
  boyunca yeniden girilmez (aynı hissede art arda zarar etmemek için).
"""

import math
from dataclasses import asdict, dataclass


@dataclass(frozen=True, slots=True)
class RiskConfig:
    max_positions: int = 10
    stop_atr: float | None = None
    atr_period: int = 14
    max_per_sector: int | None = None
    cooldown_days: int = 10

    def __post_init__(self) -> None:
        if self.max_positions < 1:
            raise ValueError("En az 1 pozisyon olmalı")
        if self.stop_atr is not None and self.stop_atr <= 0:
            raise ValueError("Stop ATR katsayısı pozitif olmalı")
        if self.max_per_sector is not None and self.max_per_sector < 1:
            raise ValueError("Sektör sınırı en az 1 olmalı")
        if self.cooldown_days < 0 or self.atr_period < 1:
            raise ValueError("Bekleme süresi ve ATR periyodu geçersiz")

    def to_dict(self) -> dict:
        return asdict(self)


def stop_price(entry_price: float, atr: float | None, config: RiskConfig) -> float | None:
    """Alış fiyatı ve ATR'ye göre zarar kes seviyesi (stop kapalıysa veya ATR yoksa None)."""
    if config.stop_atr is None or atr is None or not math.isfinite(atr) or atr <= 0:
        return None
    level = entry_price - config.stop_atr * atr
    return level if level > 0 else None


def position_budget(equity: float, config: RiskConfig) -> float:
    """Yeni bir pozisyona ayrılacak tutar."""
    return equity / config.max_positions
