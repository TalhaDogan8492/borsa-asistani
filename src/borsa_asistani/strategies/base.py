"""Strateji sözleşmesi.

Strateji tek bir hissenin geçmişine bakar ve her gün için iki şey söyler:

- `hold`: O günün kapanışından sonra bu hissede pozisyon tutmak istiyor muyum?
- `score`: Aynı gün birden çok hisse alım sinyali verirse hangisi önce alınsın?
  (büyük olan önce)

Strateji yalnızca o güne kadarki veriyi kullanmalıdır. Kararlar backtest'te
ERTESİ GÜNÜN AÇILIŞINDA uygulanır; böylece "kapanışı görüp kapanıştan almak"
gibi geleceğe bakma hatası yapılmaz.
"""

from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import ClassVar

import numpy as np
import pandas as pd

SIGNAL_COLUMNS = ["date", "hold", "score"]


class Strategy(ABC):
    name: ClassVar[str]
    title: ClassVar[str]
    description: ClassVar[str]

    @abstractmethod
    def signals(self, bars: pd.DataFrame) -> pd.DataFrame:
        """Standart fiyat tablosundan `date`, `hold` (bool), `score` (float) tablosu üretir."""

    def universe_signals(self, universe: Mapping[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
        """Bütün hisselerin sinyalleri.

        Varsayılan: her hisse yalnızca kendi geçmişine bakar. Hisseleri birbirine göre
        sıralayan stratejiler (ör. tahmin modeli) bunu ezer.
        """
        return {symbol: self.signals(bars) for symbol, bars in universe.items()}

    @property
    def params(self) -> dict[str, object]:
        """Raporlarda gösterilecek parametreler."""
        return {k: v for k, v in vars(self).items() if not k.startswith("_")}

    def __repr__(self) -> str:
        args = ", ".join(f"{k}={v}" for k, v in self.params.items())
        return f"{type(self).__name__}({args})"


def hold_from_rules(entry: pd.Series, exit_: pd.Series) -> pd.Series:
    """Giriş ve çıkış kurallarından pozisyon durumu üretir.

    Giriş koşulu oluşunca pozisyon açılır ve çıkış koşulu oluşana kadar tutulur.
    Aynı gün ikisi birden oluşursa giriş geçerlidir.
    """
    state = pd.Series(np.nan, index=entry.index)
    state[exit_.fillna(False).astype(bool)] = 0.0
    state[entry.fillna(False).astype(bool)] = 1.0
    return state.ffill().fillna(0.0).astype(bool)


def make_signals(bars: pd.DataFrame, hold: pd.Series, score: pd.Series) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": bars["date"].to_numpy(),
            "hold": hold.fillna(False).astype(bool).to_numpy(),
            "score": score.astype("float64").to_numpy(),
        }
    )
