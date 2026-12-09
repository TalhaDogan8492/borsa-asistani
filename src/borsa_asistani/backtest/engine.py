"""Portföy düzeyinde, günlük backtest motoru.

Akış (her işlem günü için):
1. Dünkü kapanışta üretilen sinyallere göre bugünün AÇILIŞINDA işlem yapılır.
2. Önce satışlar: sinyali kapanan pozisyonlar satılır.
3. Sonra alışlar: sinyal veren, elde olmayan hisseler skora göre sıralanır ve boş
   yer (`max_positions`) kadarı alınır. Her pozisyona dünkü portföy değerinin
   `1 / max_positions` kadarı ayrılır; tam sayı lot alınır.
4. Gün sonunda portföy kapanış fiyatlarıyla değerlenir.

Gerçekçilik için:
- Komisyon alışta ve satışta ayrı ayrı kesilir.
- Kayma (slippage): alış açılışın biraz üstünden, satış biraz altından gerçekleşir.
  Alış-satış makası (spread) ve fiyat adımının maliyeti bu orana dahildir.
  Fiyatlar BIST fiyat adımına YUVARLANMAZ: geçmiş fiyatlar bölünme/bedelsiz için
  geriye doğru düzeltildiğinden eski yıllarda çok küçüktür (ör. 0,45 TL). O tarihte
  gerçek fiyat çok daha yüksekti; düzeltilmiş fiyata 0,01 TL adım uygulamak her
  işleme %1-2'lik sahte bir maliyet ekler. Adım kuralları canlı (düzeltilmemiş)
  fiyatlarla çalışan sanal aracı kurumda uygulanacaktır.
- O gün işlem görmeyen (veri yok) ya da gün boyu tek fiyattan kilitli kalan
  (en yüksek = en düşük; tavan/taban kilidi) hissede işlem yapılmaz.
- Açığa satış yoktur (yalnızca alış yönlü).
"""

import math
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from borsa_asistani.strategies.base import Strategy


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    initial_cash: float = 100_000.0
    max_positions: int = 10
    #: Alış ve satışta ayrı ayrı uygulanan komisyon oranı (BSMV dahil), ör. 0.0015 = binde 1,5
    commission_rate: float = 0.0015
    #: Açılış fiyatına göre aleyhimize kayma oranı, ör. 0.001 = binde 1
    slippage: float = 0.001
    start: date | None = None
    end: date | None = None

    def __post_init__(self) -> None:
        if self.initial_cash <= 0:
            raise ValueError("Başlangıç nakdi pozitif olmalı")
        if self.max_positions < 1:
            raise ValueError("En az 1 pozisyon olmalı")
        if not (0 <= self.commission_rate < 0.1 and 0 <= self.slippage < 0.1):
            raise ValueError("Komisyon ve kayma oranları 0 ile 0.1 arasında olmalı")


@dataclass(frozen=True, slots=True)
class Trade:
    symbol: str
    entry_date: date
    entry_price: float
    exit_date: date | None  # None: pozisyon hâlâ açık
    exit_price: float  # açıksa son kapanış
    shares: int
    pnl: float  # komisyonlar düşülmüş net kâr/zarar (TL)
    return_pct: float  # komisyonlar dahil net getiri
    days: int  # pozisyonda geçen işlem günü


@dataclass
class BacktestResult:
    strategy: str
    params: dict[str, object]
    config: BacktestConfig
    symbols: list[str]
    #: Günlük portföy değeri (TL)
    equity: pd.Series
    #: Günlük yatırımda olan oran (0-1)
    exposure: pd.Series
    trades: list[Trade] = field(default_factory=list)
    #: Kıyaslama endeksi, portföyle aynı başlangıç değerine ölçeklenmiş
    benchmark: pd.Series | None = None
    benchmark_name: str | None = None

    @property
    def closed_trades(self) -> list[Trade]:
        return [t for t in self.trades if t.exit_date is not None]

    @property
    def open_trades(self) -> list[Trade]:
        return [t for t in self.trades if t.exit_date is None]


@dataclass
class _Position:
    shares: int
    entry_index: int
    entry_price: float
    cost: float  # alış komisyonu dahil ödenen toplam


def _panel(frames: dict[str, pd.DataFrame], column: str, dates: pd.DatetimeIndex) -> np.ndarray:
    return np.column_stack(
        [frames[s].set_index("date")[column].reindex(dates).to_numpy() for s in frames]
    )


def run_backtest(
    strategy: Strategy,
    universe: dict[str, pd.DataFrame],
    config: BacktestConfig | None = None,
    benchmark: pd.DataFrame | None = None,
    benchmark_name: str | None = None,
) -> BacktestResult:
    """Stratejiyi hisse evreni üzerinde dener.

    Args:
        strategy: Denenecek strateji.
        universe: Hisse kodu -> standart fiyat tablosu. Sinyallerin ısınması için
            `config.start`'tan önceki geçmiş de verilmelidir (ör. SMA200 için 200 gün).
        config: Maliyetler, nakit, tarih aralığı.
        benchmark: Kıyaslama endeksinin fiyat tablosu (ör. XU100).
    """
    config = config or BacktestConfig()
    frames = {s: b for s, b in sorted(universe.items()) if not b.empty}
    if not frames:
        raise ValueError("Backtest için veri yok")
    symbols = list(frames)

    signals = {s: strategy.signals(b) for s, b in frames.items()}
    all_dates = pd.DatetimeIndex(sorted(set().union(*(set(b["date"]) for b in frames.values()))))
    if config.end is not None:
        all_dates = all_dates[all_dates <= pd.Timestamp(config.end)]
    start_index = (
        int(all_dates.searchsorted(pd.Timestamp(config.start))) if config.start is not None else 1
    )
    start_index = max(start_index, 1)  # ilk gün için "dünkü sinyal" gerekir
    if start_index >= len(all_dates):
        raise ValueError("Seçilen tarih aralığında işlem günü yok")

    opens = _panel(frames, "open", all_dates)
    highs = _panel(frames, "high", all_dates)
    lows = _panel(frames, "low", all_dates)
    # Kapanış: işlem görmeyen günlerde son bilinen fiyatla değerlenir
    closes = pd.DataFrame(_panel(frames, "close", all_dates)).ffill().to_numpy()
    sig_frames = {s: sig.set_index("date") for s, sig in signals.items()}
    holds = (
        pd.DataFrame({s: sig_frames[s]["hold"].astype(float).reindex(all_dates) for s in symbols})
        .ffill()
        .fillna(0.0)
        .to_numpy()
        .astype(bool)
    )
    scores = np.column_stack(
        [sig_frames[s]["score"].reindex(all_dates).to_numpy(dtype="float64") for s in symbols]
    )

    tradable = ~np.isnan(opens) & ~(highs == lows)
    commission, slip = config.commission_rate, config.slippage

    cash = config.initial_cash
    positions: dict[int, _Position] = {}
    trades: list[Trade] = []
    equity_values: list[float] = []
    exposure_values: list[float] = []
    prev_equity = config.initial_cash
    dates = all_dates[start_index:]

    for i in range(start_index, len(all_dates)):
        want = holds[i - 1]

        # 1) Satışlar
        for col in [c for c in positions if not want[c] and tradable[i, c]]:
            pos = positions.pop(col)
            price = float(opens[i, col] * (1 - slip))
            proceeds = pos.shares * price * (1 - commission)
            cash += proceeds
            trades.append(
                Trade(
                    symbol=symbols[col],
                    entry_date=all_dates[pos.entry_index].date(),
                    entry_price=pos.entry_price,
                    exit_date=all_dates[i].date(),
                    exit_price=price,
                    shares=pos.shares,
                    pnl=proceeds - pos.cost,
                    return_pct=proceeds / pos.cost - 1,
                    days=i - pos.entry_index,
                )
            )

        # 2) Alışlar
        free_slots = config.max_positions - len(positions)
        if free_slots > 0:
            candidates = [
                c
                for c in np.flatnonzero(want & tradable[i])
                if c not in positions and not np.isnan(scores[i - 1, c])
            ]
            candidates.sort(key=lambda c: scores[i - 1, c], reverse=True)
            budget = prev_equity / config.max_positions
            for col in candidates[:free_slots]:
                price = float(opens[i, col] * (1 + slip))
                shares = math.floor(min(budget, cash) / (price * (1 + commission)))
                if shares < 1:
                    continue
                cost = shares * price * (1 + commission)
                cash -= cost
                positions[col] = _Position(shares, i, price, cost)

        # 3) Gün sonu değerleme
        invested = sum(p.shares * closes[i, c] for c, p in positions.items())
        prev_equity = cash + invested
        equity_values.append(prev_equity)
        exposure_values.append(invested / prev_equity if prev_equity > 0 else 0.0)

    last = len(all_dates) - 1
    for col, pos in positions.items():
        value = pos.shares * closes[last, col]
        trades.append(
            Trade(
                symbol=symbols[col],
                entry_date=all_dates[pos.entry_index].date(),
                entry_price=pos.entry_price,
                exit_date=None,
                exit_price=float(closes[last, col]),
                shares=pos.shares,
                pnl=value - pos.cost,
                return_pct=value / pos.cost - 1,
                days=last - pos.entry_index,
            )
        )

    equity = pd.Series(equity_values, index=dates, name="equity")
    bench = None
    if benchmark is not None and not benchmark.empty:
        series = benchmark.set_index("date")["close"].reindex(dates).ffill().dropna()
        if not series.empty:
            bench = series / series.iloc[0] * config.initial_cash
            bench.name = benchmark_name or "benchmark"

    return BacktestResult(
        strategy=strategy.name,
        params=strategy.params,
        config=config,
        symbols=symbols,
        equity=equity,
        exposure=pd.Series(exposure_values, index=dates, name="exposure"),
        trades=sorted(trades, key=lambda t: (t.entry_date, t.symbol)),
        benchmark=bench,
        benchmark_name=benchmark_name,
    )
