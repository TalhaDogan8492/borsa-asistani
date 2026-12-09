"""Trend takibi: yükselen trenddeki hisseleri tut, trend bozulunca çık."""

from dataclasses import dataclass

import pandas as pd

from borsa_asistani.analysis.indicators import roc, sma
from borsa_asistani.strategies.base import Strategy, make_signals


@dataclass(repr=False)
class TrendFollowing(Strategy):
    """Kısa ortalama uzun ortalamanın, fiyat da uzun ortalamanın üstündeyken tut.

    - Tut: SMA(kısa) > SMA(uzun) VE kapanış > SMA(uzun)
    - Sıralama: son `momentum` günlük getiri (güçlü olan önce alınır)
    """

    name = "trend"
    title = "Trend takibi"
    description = "SMA50 > SMA200 ve fiyat SMA200 üstündeyken tutar; momentuma göre sıralar."

    fast: int = 50
    slow: int = 200
    momentum: int = 126

    def __post_init__(self) -> None:
        if not 0 < self.fast < self.slow:
            raise ValueError("Kısa ortalama uzun ortalamadan kısa olmalı")

    def signals(self, bars: pd.DataFrame) -> pd.DataFrame:
        close = bars["close"]
        slow = sma(close, self.slow)
        hold = (sma(close, self.fast) > slow) & (close > slow)
        return make_signals(bars, hold, roc(close, self.momentum))
