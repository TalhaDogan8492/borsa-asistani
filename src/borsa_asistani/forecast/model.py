"""LightGBM modelleri: bir süre için endeksi geçme olasılığı ve getiri aralığı.

Her süre (1 hafta, 1 ay, 3 ay) için dört model eğitilir:

- **Yön:** Hissenin bu sürede endeksi geçme olasılığı (ikili sınıflama).
- **Aralık:** Hissenin bu süredeki getirisinin %10, %50 ve %90'lık dilimleri
  (kantil regresyonu). %10–%90 arası, "10 durumdan 8'inde getiri bu aralıkta kalır"
  anlamına gelir; ortası beklenen (medyan) getiridir.

Ayarlar bilerek tutucudur (az yaprak, düşük öğrenme hızı, büyük yaprak alt sınırı,
satır ve sütun örnekleme): borsa verisinde sinyal zayıf, gürültü güçlüdür; esnek
model geçmişi ezberler.
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd

from borsa_asistani.forecast.calibration import Calibration
from borsa_asistani.forecast.features import horizon_days

QUANTILES = (0.1, 0.5, 0.9)
ROUNDS = 300
BASE_PARAMS: dict[str, object] = {
    "learning_rate": 0.03,
    "num_leaves": 15,
    "max_depth": 6,
    "feature_fraction": 0.7,
    "bagging_fraction": 0.7,
    "bagging_freq": 1,
    "lambda_l2": 5.0,
    "seed": 42,
    "deterministic": True,
    "force_row_wise": True,
    "verbose": -1,
}
#: Bir yapraktaki en az satır: veri büyüdükçe artar (aşırı öğrenmeye karşı)
MIN_LEAF = 100
LEAF_FRACTION = 1 / 400


def _params(rows: int, threads: int, **extra: object) -> dict[str, object]:
    return {
        **BASE_PARAMS,
        "min_data_in_leaf": max(MIN_LEAF, int(rows * LEAF_FRACTION)),
        "num_threads": threads,
        **extra,
    }


def _quantile_name(q: float) -> str:
    return f"q{round(q * 100):02d}"


@dataclass
class HorizonModel:
    horizon: str
    features: list[str]
    direction: lgb.Booster
    quantiles: dict[float, lgb.Booster]
    #: Eğitimde kullanılan en son hedef günü (bundan sonrası modelin görmediği dönem)
    trained_until: date
    rows: int
    #: Görülmemiş dönem tahminleriyle yapılan olasılık/aralık ayarı
    calibration: Calibration = field(default_factory=Calibration)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def days(self) -> int:
        return horizon_days(self.horizon)

    def predict(self, frame: pd.DataFrame, calibrated: bool = True) -> pd.DataFrame:
        """Satırlar için `olasilik`, `alt`, `orta`, `ust` (basit getiri, ör. 0.05 = %5).

        `calibrated=False`: ayar uygulanmamış ham model çıktısı.
        """
        x = frame[self.features].to_numpy(dtype="float32")
        out = pd.DataFrame(index=frame.index)
        out["olasilik"] = self.direction.predict(x)
        bands = np.column_stack([self.quantiles[q].predict(x) for q in QUANTILES])
        bands.sort(axis=1)  # kantiller ayrı modellerden geldiği için kesişebilir
        for name, column in zip(("alt", "orta", "ust"), bands.T, strict=True):
            out[name] = np.expm1(column)
        return self.calibration.apply(out) if calibrated else out

    def save(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.direction.save_model(folder / "yon.txt")
        for q, booster in self.quantiles.items():
            booster.save_model(folder / f"{_quantile_name(q)}.txt")
        info = {
            "horizon": self.horizon,
            "features": self.features,
            "trained_until": self.trained_until.isoformat(),
            "rows": self.rows,
            "calibration": self.calibration.to_dict(),
            "created_at": self.created_at.isoformat(),
            "lightgbm": lgb.__version__,
        }
        (folder / "bilgi.json").write_text(json.dumps(info, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, folder: Path) -> "HorizonModel":
        info = json.loads((folder / "bilgi.json").read_text(encoding="utf-8"))
        return cls(
            horizon=info["horizon"],
            features=info["features"],
            direction=lgb.Booster(model_file=folder / "yon.txt"),
            quantiles={
                q: lgb.Booster(model_file=folder / f"{_quantile_name(q)}.txt") for q in QUANTILES
            },
            trained_until=date.fromisoformat(info["trained_until"]),
            rows=info["rows"],
            calibration=Calibration(**info.get("calibration", {})),
            created_at=datetime.fromisoformat(info["created_at"]),
        )


def fit(
    rows: pd.DataFrame,
    horizon: str,
    features: list[str],
    threads: int = 0,
    rounds: int = ROUNDS,
) -> HorizonModel:
    """Hedefi bilinen satırlardan (bkz. `FeatureSet.rows`) bir sürenin modellerini eğitir."""
    rows = rows.dropna(subset=["getiri", "fazla"])
    if len(rows) < MIN_LEAF * 4:
        raise ValueError(f"Eğitim için yeterli satır yok ({len(rows)})")
    x = rows[features].to_numpy(dtype="float32")
    params = _params(len(rows), threads)

    def train(label: np.ndarray, **extra: object) -> lgb.Booster:
        data = lgb.Dataset(x, label=label, feature_name=features, free_raw_data=True)
        return lgb.train({**params, **extra}, data, num_boost_round=rounds)

    direction = train((rows["fazla"] > 0).to_numpy(dtype="float32"), objective="binary")
    target = rows["getiri"].to_numpy(dtype="float32")
    quantiles = {q: train(target, objective="quantile", alpha=q) for q in QUANTILES}
    return HorizonModel(
        horizon=horizon,
        features=list(features),
        direction=direction,
        quantiles=quantiles,
        trained_until=pd.Timestamp(rows["hedef_gun"].max()).date(),
        rows=len(rows),
    )
