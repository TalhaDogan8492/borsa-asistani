"""Ortalamaya dönüş: yükselen trendde kısa süreli aşırı satılan hisseyi al, toparlanınca sat."""

from dataclasses import dataclass

import pandas as pd

from borsa_asistani.analysis.indicators import rsi, sma
from borsa_asistani.strategies.base import Strategy, hold_from_rules, make_signals


@dataclass(repr=False)
class MeanReversion(Strategy):
    """Kısa vadeli RSI ile geri çekilme alımı (L. Connors'ın RSI(2) yaklaşımı).

    - Giriş: kapanış > SMA(trend) VE RSI(rsi_period) < `entry_rsi`
    - Çıkış: kapanış > SMA(exit_ma) (fiyat kısa ortalamaya geri döndü)
    - Sıralama: RSI ne kadar düşükse o kadar önce
    """

    name = "donus"
    title = "Ortalamaya dönüş"
    description = "Fiyat SMA200 üstündeyken RSI(2) < 10 olunca alır, SMA5 üstüne çıkınca satar."

    trend: int = 200
    rsi_period: int = 2
    entry_rsi: float = 10.0
    exit_ma: int = 5

    def signals(self, bars: pd.DataFrame) -> pd.DataFrame:
        close = bars["close"]
        oscillator = rsi(close, self.rsi_period)
        entry = (close > sma(close, self.trend)) & (oscillator < self.entry_rsi)
        exit_ = close > sma(close, self.exit_ma)
        return make_signals(bars, hold_from_rules(entry, exit_), -oscillator)
