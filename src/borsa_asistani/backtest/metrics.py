"""Backtest performans ölçütleri.

Yıllıklandırmada yılda 252 işlem günü varsayılır. Sharpe oranı risksiz faiz
0 kabul edilerek hesaplanır; Türkiye'de faiz yüksek olduğu için bu oran
stratejiyi olduğundan iyi gösterebilir. Asıl karşılaştırma ölçütü, aynı
dönemde endeksin (XU100) getirisidir.
"""

import math
from dataclasses import dataclass

import pandas as pd

from borsa_asistani.backtest.engine import BacktestResult

TRADING_DAYS = 252


@dataclass(frozen=True, slots=True)
class SeriesStats:
    total_return: float
    cagr: float
    max_drawdown: float  # negatif, ör. -0.35 = %35 düşüş
    volatility: float
    sharpe: float


@dataclass(frozen=True, slots=True)
class TradeStats:
    count: int
    open_count: int
    win_rate: float
    avg_win: float
    avg_loss: float
    profit_factor: float  # toplam kâr / toplam zarar
    avg_days: float


@dataclass(frozen=True, slots=True)
class Report:
    strategy: SeriesStats
    benchmark: SeriesStats | None
    trades: TradeStats
    exposure: float
    start: str
    end: str


def drawdown(equity: pd.Series) -> pd.Series:
    """Her gün, o güne kadarki zirveden düşüş oranı (0 veya negatif)."""
    return equity / equity.cummax() - 1


def series_stats(equity: pd.Series) -> SeriesStats:
    if len(equity) < 2:
        return SeriesStats(0.0, 0.0, 0.0, 0.0, 0.0)
    total = equity.iloc[-1] / equity.iloc[0] - 1
    years = (equity.index[-1] - equity.index[0]).days / 365.25
    cagr = (1 + total) ** (1 / years) - 1 if years > 0 and total > -1 else -1.0
    daily = equity.pct_change().dropna()
    std = daily.std()
    volatility = std * math.sqrt(TRADING_DAYS) if std == std else 0.0
    sharpe = daily.mean() / std * math.sqrt(TRADING_DAYS) if std and std == std else 0.0
    return SeriesStats(
        total_return=float(total),
        cagr=float(cagr),
        max_drawdown=float(drawdown(equity).min()),
        volatility=float(volatility),
        sharpe=float(sharpe),
    )


def trade_stats(result: BacktestResult) -> TradeStats:
    closed = result.closed_trades
    wins = [t.pnl for t in closed if t.pnl > 0]
    losses = [t.pnl for t in closed if t.pnl <= 0]
    gross_loss = -sum(losses)
    return TradeStats(
        count=len(closed),
        open_count=len(result.open_trades),
        win_rate=len(wins) / len(closed) if closed else 0.0,
        avg_win=sum(wins) / len(wins) if wins else 0.0,
        avg_loss=sum(losses) / len(losses) if losses else 0.0,
        profit_factor=sum(wins) / gross_loss if gross_loss > 0 else math.inf if wins else 0.0,
        avg_days=sum(t.days for t in closed) / len(closed) if closed else 0.0,
    )


def summarize(result: BacktestResult) -> Report:
    return Report(
        strategy=series_stats(result.equity),
        benchmark=series_stats(result.benchmark) if result.benchmark is not None else None,
        trades=trade_stats(result),
        exposure=float(result.exposure.mean()) if len(result.exposure) else 0.0,
        start=str(result.equity.index[0].date()),
        end=str(result.equity.index[-1].date()),
    )
