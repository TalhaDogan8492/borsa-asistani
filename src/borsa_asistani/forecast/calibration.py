"""Olasılık ve getiri aralığının ayarı (kalibrasyon).

Ağaç modelleri hisseleri doğru sıraya koysa bile verdikleri olasılık "gerçek oran"
değildir; borsada hisselerin çoğu endeksin gerisinde kaldığı için ham olasılık
genellikle iyimserdir. Kantil modellerinin aralığı da geçmişte daha sakin dönemler
gördüyse dar kalır. İkisi de modelin **görmediği** dönemdeki tahminlerle düzeltilir:

- **Olasılık:** `p' = σ(a · logit(p) + b)` (Platt ölçeklemesi). Sıralamayı değiştirmez,
  yalnızca yüzdeleri gerçekleşen oranlara yaklaştırır.
- **Aralık:** Ortadan uzaklıklar (logaritmik getiride) tek bir katsayıyla genişletilir
  veya daraltılır; katsayı, gerçekleşen getirilerin %80'i aralıkta kalacak şekilde seçilir.
"""

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

#: Hedef kapsama: getirinin %10–%90 aralığında kalma oranı
TARGET_COVERAGE = 0.8
#: Ayar için gereken en az sonucu bilinen tahmin
MIN_ROWS = 500
_EPS = 1e-6


def _logit(p: np.ndarray) -> np.ndarray:
    p = np.clip(p, _EPS, 1 - _EPS)
    return np.log(p / (1 - p))


@dataclass(frozen=True, slots=True)
class Calibration:
    slope: float = 1.0
    intercept: float = 0.0
    band: float = 1.0
    rows: int = 0

    def probability(self, p: np.ndarray) -> np.ndarray:
        return 1 / (1 + np.exp(-(self.slope * _logit(np.asarray(p)) + self.intercept)))

    def bands(
        self, low: np.ndarray, mid: np.ndarray, high: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Basit getiri cinsinden (alt, orta, üst) aralığını katsayıyla ölçekler."""
        center = np.log1p(mid)
        down = center - np.log1p(low)
        up = np.log1p(high) - center
        return (
            np.expm1(center - self.band * down),
            np.asarray(mid),
            np.expm1(center + self.band * up),
        )

    def apply(self, frame: pd.DataFrame) -> pd.DataFrame:
        """`olasilik`, `alt`, `orta`, `ust` sütunlarını ayarlanmış değerlerle değiştirir."""
        out = frame.copy()
        out["olasilik"] = self.probability(frame["olasilik"].to_numpy())
        out["alt"], out["orta"], out["ust"] = self.bands(
            frame["alt"].to_numpy(), frame["orta"].to_numpy(), frame["ust"].to_numpy()
        )
        return out

    def to_dict(self) -> dict:
        return asdict(self)


def _platt(score: np.ndarray, outcome: np.ndarray) -> tuple[float, float]:
    """Tek değişkenli lojistik regresyon (Newton yöntemi, hafif ceza ile)."""
    x = _logit(score)
    a, b = 1.0, 0.0
    for _ in range(50):
        p = 1 / (1 + np.exp(-(a * x + b)))
        w = p * (1 - p)
        grad = np.array([np.sum((p - outcome) * x) + 1e-3 * (a - 1), np.sum(p - outcome)])
        hess = np.array(
            [[np.sum(w * x * x) + 1e-3, np.sum(w * x)], [np.sum(w * x), np.sum(w) + 1e-9]]
        )
        step = np.linalg.solve(hess, grad)
        a, b = a - step[0], b - step[1]
        if np.abs(step).max() < 1e-8:
            break
    return float(a), float(b)


def _band(frame: pd.DataFrame) -> float:
    """Gerçekleşen getirilerin `TARGET_COVERAGE` kadarını kapsayan genişletme katsayısı."""
    realized = frame["getiri"].to_numpy()  # logaritmik
    center = np.log1p(frame["orta"].to_numpy())
    down = center - np.log1p(frame["alt"].to_numpy())
    up = np.log1p(frame["ust"].to_numpy()) - center
    gap = realized - center
    width = np.where(gap >= 0, up, down)
    needed = np.abs(gap) / np.maximum(width, _EPS)
    return float(np.quantile(needed, TARGET_COVERAGE))


def fit_calibration(predictions: pd.DataFrame) -> Calibration:
    """Sonucu bilinen ham tahminlerden (`olasilik`, `alt`, `orta`, `ust`, `getiri`,
    `fazla`) ayar. Yeterli satır yoksa ayar yapılmaz."""
    known = predictions.dropna(subset=["getiri", "fazla"])
    if len(known) < MIN_ROWS:
        return Calibration()
    outcome = (known["fazla"] > 0).to_numpy(dtype="float64")
    slope, intercept = _platt(known["olasilik"].to_numpy(), outcome)
    return Calibration(slope, intercept, _band(known), len(known))
