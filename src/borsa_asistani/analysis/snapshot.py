"""Bir hissenin son gününe ait indikatör özeti ve stratejilerin durumu.

Telegram `/hisse` komutu ve web paneli hisse sayfası aynı hesabı kullanır.
"""

import math
from dataclasses import dataclass
from datetime import date

import pandas as pd

from borsa_asistani.analysis.indicators import atr, rsi, sma, volume_ratio
from borsa_asistani.strategies import STRATEGIES


@dataclass(frozen=True, slots=True)
class StrategyState:
    name: str
    title: str
    hold: bool


@dataclass(frozen=True, slots=True)
class StockSnapshot:
    day: date
    close: float
    change: float  # bir önceki kapanışa göre
    sma50: float
    sma200: float
    rsi14: float
    rsi2: float
    atr14: float
    volume_ratio: float
    strategies: tuple[StrategyState, ...]

    @property
    def atr_pct(self) -> float:
        return self.atr14 / self.close if self.close else math.nan


def _last(series: pd.Series) -> float:
    value = series.iloc[-1] if len(series) else math.nan
    return float(value) if pd.notna(value) else math.nan


def snapshot(bars: pd.DataFrame) -> StockSnapshot:
    """Standart fiyat tablosunun son günü için özet. Tablo boş olmamalı."""
    if bars.empty:
        raise ValueError("Fiyat verisi boş")
    close = bars["close"]
    last = float(close.iloc[-1])
    previous = float(close.iloc[-2]) if len(close) > 1 else math.nan
    states = tuple(
        StrategyState(name, cls.title, bool(cls().signals(bars)["hold"].iloc[-1]))
        for name, cls in sorted(STRATEGIES.items())
    )
    return StockSnapshot(
        day=bars["date"].iloc[-1].date(),
        close=last,
        change=last / previous - 1 if previous else math.nan,
        sma50=_last(sma(close, 50)),
        sma200=_last(sma(close, 200)),
        rsi14=_last(rsi(close, 14)),
        rsi2=_last(rsi(close, 2)),
        atr14=_last(atr(bars, 14)),
        volume_ratio=_last(volume_ratio(bars["volume"], 20)),
        strategies=states,
    )
