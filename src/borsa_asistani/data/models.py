"""Ortak veri dili.

Hangi kaynaktan gelirse gelsin, günlük fiyatlar uygulamanın geri kalanına hep
aynı biçimde verilir:

| sütun  | tip            | açıklama                         |
| ------ | -------------- | -------------------------------- |
| date   | datetime64[ns] | işlem günü (piyasanın yerel günü)|
| open   | float64        | açılış                           |
| high   | float64        | en yüksek                        |
| low    | float64        | en düşük                         |
| close  | float64        | kapanış                          |
| volume | float64        | işlem hacmi (adet)               |

Satırlar tarihe göre sıralıdır ve her gün yalnızca bir kez bulunur.
"""

from dataclasses import dataclass
from datetime import date

import pandas as pd

from borsa_asistani.core.markets import Market

BAR_COLUMNS = ["date", "open", "high", "low", "close", "volume"]
PRICE_COLUMNS = ["open", "high", "low", "close"]


@dataclass(frozen=True, slots=True)
class Instrument:
    symbol: str
    name: str
    market: Market
    #: Fiyatların para birimi (TL, USD)
    currency: str = ""
    #: Kaynak listeyle birlikte veriyorsa sektör (ör. ABD'de GICS sektörü)
    sector: str = ""
    #: Hissenin takip edilen endekse giriş günü (biliniyorsa; backtest'te kullanılır)
    added: date | None = None


class BarValidationError(ValueError):
    """Fiyat tablosu standart biçime uymuyor."""


def empty_bars() -> pd.DataFrame:
    """Standart biçimde boş fiyat tablosu."""
    frame = pd.DataFrame({column: pd.Series(dtype="float64") for column in BAR_COLUMNS})
    return frame.astype({"date": "datetime64[ns]"})


def validate_bars(bars: pd.DataFrame) -> pd.DataFrame:
    """Fiyat tablosunu denetler ve standart biçime getirir.

    Sütunları seçer, tipleri düzeltir, tarihe göre sıralar. Aynı gün birden çok
    kez varsa son satır geçerli olur. Bozuk veri (eksik değer, sıfır/negatif fiyat,
    tutarsız en yüksek/en düşük) sessizce düzeltilmez, hata verilir.
    """
    missing = [column for column in BAR_COLUMNS if column not in bars.columns]
    if missing:
        raise BarValidationError(f"Eksik sütunlar: {missing}")

    frame = bars[BAR_COLUMNS].copy()
    frame["date"] = pd.to_datetime(frame["date"])
    if frame["date"].dt.tz is not None:
        frame["date"] = frame["date"].dt.tz_localize(None)
    frame["date"] = frame["date"].dt.normalize().astype("datetime64[ns]")
    frame[BAR_COLUMNS[1:]] = frame[BAR_COLUMNS[1:]].astype("float64")

    frame = frame.drop_duplicates(subset="date", keep="last")
    frame = frame.sort_values("date").reset_index(drop=True)

    if frame.isna().any().any():
        rows = frame[frame.isna().any(axis=1)]["date"].dt.date.tolist()
        raise BarValidationError(f"Eksik değer içeren günler: {rows[:5]}")

    if (frame[PRICE_COLUMNS] <= 0).any().any():
        rows = frame[(frame[PRICE_COLUMNS] <= 0).any(axis=1)]["date"].dt.date.tolist()
        raise BarValidationError(f"Sıfır veya negatif fiyat: {rows[:5]}")

    if (frame["volume"] < 0).any():
        raise BarValidationError("Negatif işlem hacmi")

    # Küçük kayan nokta farklarını hata saymamak için ufak bir pay bırakılır
    tolerance = 1e-9
    upper = frame[["open", "close", "low"]].max(axis=1)
    lower = frame[["open", "close", "high"]].min(axis=1)
    broken = (frame["high"] < upper * (1 - tolerance)) | (frame["low"] > lower * (1 + tolerance))
    if broken.any():
        rows = frame[broken]["date"].dt.date.tolist()
        raise BarValidationError(f"En yüksek/en düşük fiyat tutarsız: {rows[:5]}")

    return frame
