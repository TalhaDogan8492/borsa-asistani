"""Sanal portföyün performans istatistikleri (Telegram ve web paneli için ortak).

Değer geçmişi `snapshots` tablosundan gelir. Kıyaslama endeksinin getirisi,
portföyün ilk ve son işlenen günündeki kapanışlarla hesaplanır.
"""

import math
from dataclasses import dataclass
from datetime import date

import pandas as pd

from borsa_asistani.backtest.metrics import drawdown
from borsa_asistani.portfolio.db import Portfolio
from borsa_asistani.portfolio.manager import equity_of


@dataclass(frozen=True, slots=True)
class PortfolioStats:
    equity: float
    cash: float
    initial_cash: float
    total_return: float
    #: Son iki işlenen gün arasındaki değişim (tek gün işlendiyse None)
    day_change: float | None
    first: date | None
    last: date | None
    sessions: int
    #: Aynı dönemde kıyaslama endeksinin getirisi (veri yoksa None)
    benchmark_return: float | None
    max_drawdown: float
    trades: int
    win_rate: float | None
    realized_pnl: float

    @property
    def excess_return(self) -> float | None:
        if self.benchmark_return is None:
            return None
        return self.total_return - self.benchmark_return


def equity_curve(portfolio: Portfolio) -> pd.Series:
    """İşlenen her günün kapanışındaki portföy değeri (tarih dizinli)."""
    snapshots = portfolio.snapshots
    return pd.Series(
        [s.equity for s in snapshots],
        index=pd.to_datetime([s.day for s in snapshots]),
        dtype="float64",
    )


def benchmark_closes(benchmark: pd.DataFrame | None) -> pd.Series:
    """Standart fiyat tablosundan tarih dizinli kapanış serisi."""
    if benchmark is None or benchmark.empty:
        return pd.Series(dtype="float64")
    return benchmark.set_index("date")["close"].astype("float64")


def close_on_or_before(closes: pd.Series, day: date) -> float | None:
    upto = closes.loc[: pd.Timestamp(day)]
    return None if upto.empty else float(upto.iloc[-1])


def portfolio_stats(portfolio: Portfolio, benchmark: pd.DataFrame | None = None) -> PortfolioStats:
    curve = equity_curve(portfolio)
    equity = float(curve.iloc[-1]) if len(curve) else equity_of(portfolio)
    first = portfolio.snapshots[0].day if portfolio.snapshots else None
    last = portfolio.snapshots[-1].day if portfolio.snapshots else None

    bench_return = None
    closes = benchmark_closes(benchmark)
    if first and last and not closes.empty:
        start, end = close_on_or_before(closes, first), close_on_or_before(closes, last)
        if start and end:
            bench_return = end / start - 1

    trades = portfolio.trades
    wins = sum(t.pnl > 0 for t in trades)
    return PortfolioStats(
        equity=equity,
        cash=portfolio.cash,
        initial_cash=portfolio.initial_cash,
        total_return=equity / portfolio.initial_cash - 1,
        day_change=float(curve.iloc[-1] / curve.iloc[-2] - 1) if len(curve) > 1 else None,
        first=first,
        last=last,
        sessions=len(curve),
        benchmark_return=bench_return,
        max_drawdown=float(drawdown(curve).min()) if len(curve) else 0.0,
        trades=len(trades),
        win_rate=wins / len(trades) if trades else None,
        realized_pnl=float(sum(t.pnl for t in trades)),
    )


def scaled_benchmark(closes: pd.Series, start: date, end: date, base: float) -> pd.Series:
    """Endeksi `start` günü `base` değerine eşitlenmiş olarak `start`-`end` arasında verir."""
    first = close_on_or_before(closes, start)
    if first is None or not math.isfinite(first) or first <= 0:
        return pd.Series(dtype="float64")
    window = closes.loc[pd.Timestamp(start) : pd.Timestamp(end)]
    return window / first * base
