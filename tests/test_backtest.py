import math
from datetime import date

import pandas as pd
import pytest
from helpers import make_bars

from borsa_asistani.backtest.bist_rules import round_to_tick, tick_size
from borsa_asistani.backtest.engine import BacktestConfig, run_backtest
from borsa_asistani.backtest.metrics import series_stats, summarize, trade_stats
from borsa_asistani.backtest.report import pct, render_html, yearly_returns
from borsa_asistani.strategies.base import Strategy, make_signals
from borsa_asistani.trading.risk import RiskConfig

FREE = {"commission_rate": 0.0, "slippage": 0.0}


class Scripted(Strategy):
    """Testte elle belirlenen günlerde pozisyon tutan strateji."""

    name = "elle"
    title = "Elle"
    description = "test"

    def __init__(self, hold_days: dict[str, list[int]], scores: dict[str, float] | None = None):
        self._hold = hold_days
        self._scores = scores or {}

    def signals(self, bars):
        symbol = bars.attrs["symbol"]
        hold = pd.Series(False, index=bars.index)
        hold.iloc[self._hold.get(symbol, [])] = True
        score = pd.Series(self._scores.get(symbol, 0.0), index=bars.index)
        return make_signals(bars, hold, score)


def flat(symbol, price=10.0, days=10, opens=None):
    bars = make_bars(date(2026, 1, 5), date(2026, 3, 31)).head(days).copy()
    bars["close"] = price
    bars["open"] = opens if opens is not None else price
    bars["high"] = bars[["open", "close"]].max(axis=1) + 0.5
    bars["low"] = bars[["open", "close"]].min(axis=1) - 0.5
    bars.attrs["symbol"] = symbol
    return bars


# --- BIST kuralları ---------------------------------------------------------


@pytest.mark.parametrize(
    ("price", "tick"),
    [(5, 0.01), (19.99, 0.01), (20, 0.02), (99.95, 0.05), (100, 0.10), (300, 0.25), (2600, 2.5)],
)
def test_fiyat_adimi(price, tick):
    assert tick_size(price) == tick


def test_adima_yuvarlama_aleyhimize():
    assert round_to_tick(10.001, up=True) == 10.01
    assert round_to_tick(10.009, up=False) == 10.0
    assert round_to_tick(10.0, up=True) == 10.0  # zaten adımda
    assert round_to_tick(123.456, up=False) == 123.4
    assert round_to_tick(2600.1, up=True) == 2602.5


# --- motor --------------------------------------------------------------------


def test_duzeltilmis_kucuk_fiyat_adima_yuvarlanmaz():
    bars = flat("A", price=0.4537)
    result = run_backtest(
        Scripted({"A": [0, 1]}),
        {"A": bars},
        BacktestConfig(risk=RiskConfig(max_positions=1), **FREE),
    )
    (trade,) = result.trades
    assert trade.entry_price == pytest.approx(0.4537)
    assert trade.pnl == pytest.approx(0)


def test_sinyal_ertesi_gun_acilista_uygulanir():
    opens = [10, 10, 11, 11, 12, 13, 13, 13, 13, 13]
    bars = flat("A", opens=opens)
    bars["close"] = opens
    result = run_backtest(
        Scripted({"A": [1, 2, 3]}),
        {"A": bars},
        BacktestConfig(initial_cash=1000, risk=RiskConfig(max_positions=1), **FREE),
    )
    (trade,) = result.trades
    assert trade.entry_date == bars["date"].iloc[2].date()  # 1. gün sinyal -> 2. gün alış
    assert trade.entry_price == 11
    assert trade.shares == 90  # 1000 / 11
    # 3. gün kapanışından sonra hâlâ tutuluyor; 4. gün kapanışında sinyal kapanır -> 5. gün satış
    assert trade.exit_date == bars["date"].iloc[5].date()
    assert trade.exit_price == 13
    assert trade.pnl == pytest.approx(180)
    assert result.equity.iloc[-1] == pytest.approx(1180)


def test_komisyon_ve_kayma():
    result = run_backtest(
        Scripted({"A": [0, 1, 2]}),
        {"A": flat("A")},
        BacktestConfig(
            initial_cash=1000, risk=RiskConfig(max_positions=1), commission_rate=0.01, slippage=0.01
        ),
    )
    (trade,) = result.trades
    assert trade.entry_price == pytest.approx(10.10)  # 10 * 1.01
    assert trade.shares == math.floor(1000 / (10 * 1.01 * 1.01))
    assert trade.exit_price == pytest.approx(9.90)  # 10 * 0.99
    expected = trade.shares * 10 * 0.99 * 0.99 - trade.shares * 10 * 1.01 * 1.01
    assert trade.pnl == pytest.approx(expected)


def test_kilitli_gunde_islem_yapilmaz():
    bars = flat("A")
    bars.loc[1, ["high", "low"]] = 10.0  # 1. gün tavan/taban kilidi
    result = run_backtest(
        Scripted({"A": list(range(10))}),
        {"A": bars},
        BacktestConfig(risk=RiskConfig(max_positions=1), **FREE),
    )
    assert result.trades[0].entry_date == bars["date"].iloc[2].date()


def test_pozisyon_siniri_ve_skor_sirasi():
    universe = {s: flat(s) for s in ["A", "B", "C"]}
    strategy = Scripted({s: list(range(10)) for s in universe}, scores={"A": 1, "B": 3, "C": 2})
    result = run_backtest(
        strategy, universe, BacktestConfig(risk=RiskConfig(max_positions=2), **FREE)
    )
    assert sorted(t.symbol for t in result.trades) == ["B", "C"]
    assert all(t.exit_date is None for t in result.trades)  # dönem sonunda hâlâ açık
    assert result.exposure.iloc[-1] == pytest.approx(1.0, abs=0.01)


def test_baslangic_tarihi_ve_nakit_korunur():
    bars = flat("A")
    result = run_backtest(
        Scripted({}),
        {"A": bars},
        BacktestConfig(initial_cash=5000, start=bars["date"].iloc[5].date(), **FREE),
    )
    assert result.equity.index[0] == bars["date"].iloc[5]
    assert (result.equity == 5000).all()
    assert result.trades == []


def test_gecersiz_ayarlar():
    with pytest.raises(ValueError):
        RiskConfig(max_positions=0)
    with pytest.raises(ValueError):
        run_backtest(Scripted({}), {})


def test_kiyaslama_ayni_baslangica_olceklenir():
    bars = flat("A")
    bench = flat("XU100", price=0).assign(close=range(100, 110), open=100, high=200, low=50)
    result = run_backtest(
        Scripted({}), {"A": bars}, BacktestConfig(initial_cash=1000), benchmark=bench
    )
    assert result.benchmark.iloc[0] == 1000
    assert result.benchmark.iloc[-1] == pytest.approx(1000 * 109 / 101)


# --- metrikler ve rapor ------------------------------------------------------


def test_seri_olcutleri():
    idx = pd.to_datetime(["2025-01-01", "2025-06-01", "2025-09-01", "2026-01-01"])
    stats = series_stats(pd.Series([100.0, 110, 99, 121], index=idx))
    assert stats.total_return == pytest.approx(0.21)
    assert stats.max_drawdown == pytest.approx(99 / 110 - 1)
    assert stats.cagr == pytest.approx(0.21, abs=0.01)  # ~1 yıl


def test_islem_olcutleri_ve_rapor():
    opens = [10, 10, 12, 12, 12, 9, 9, 9, 9, 9]
    a = flat("A", opens=opens)
    result = run_backtest(
        Scripted({"A": [0, 1, 4, 5, 6]}),
        {"A": a},
        BacktestConfig(initial_cash=1000, risk=RiskConfig(max_positions=1), **FREE),
    )
    stats = trade_stats(result)
    # 0-1. günler: 1. gün al, 3. gün sat; 4-6. günler: 5. gün al, 8. gün sat
    assert stats.count == 2
    assert 0 <= stats.win_rate <= 1

    page = render_html(result)
    assert page.startswith("<!DOCTYPE html>")
    assert "chart-data" in page
    assert "yatırım tavsiyesi" in page
    report = summarize(result)
    assert report.start == str(result.equity.index[0].date())


def test_rapor_sembol_adini_kacisla_yazar():
    bars = flat("<x>")
    result = run_backtest(Scripted({"<x>": list(range(10))}), {"<x>": bars}, BacktestConfig(**FREE))
    page = render_html(result)
    assert "<td><x></td>" not in page
    assert "&lt;x&gt;" in page


def test_yillik_getiri_ve_bicim():
    idx = pd.to_datetime(["2024-01-02", "2024-12-31", "2025-12-31"])
    assert yearly_returns(pd.Series([100.0, 120, 90], index=idx)) == {
        2024: pytest.approx(0.2),
        2025: pytest.approx(-0.25),
    }
    assert pct(0.1234) == "%12,3"
    assert pct(-0.05) == "-%5,0"


def test_stop_loss_ve_bekleme_suresi():
    bars = flat("A", price=100.0, days=10)
    bars["high"], bars["low"] = 101.0, 99.0  # ATR ~ 2
    bars.loc[4, ["open", "close"]] = 97.0  # stopun (96) üstünde açılış
    bars.loc[4, "low"] = 80.0  # gün içinde sert düşüş
    bars.loc[4, "high"] = 98.0
    risk = RiskConfig(max_positions=1, stop_atr=2, atr_period=2, cooldown_days=3)
    result = run_backtest(
        Scripted({"A": list(range(2, 10))}), {"A": bars}, BacktestConfig(risk=risk, **FREE)
    )
    first, *rest = result.trades
    assert first.entry_date == bars["date"].iloc[3].date()  # 2. gün sinyal (ATR hazır)
    assert first.reason == "stop"
    assert first.exit_date == bars["date"].iloc[4].date()
    assert first.exit_price == pytest.approx(96.0)  # 100 - 2*2
    # bekleme süresi: 4. gün stop -> 5,6,7. günler girilmez, 8. gün yeniden alınır
    assert rest and rest[0].entry_date == bars["date"].iloc[8].date()


def test_sektor_siniri_backtestte():
    universe = {s: flat(s) for s in ["A", "B", "C"]}
    strategy = Scripted({s: list(range(10)) for s in universe}, scores={"A": 3, "B": 2, "C": 1})
    result = run_backtest(
        strategy,
        universe,
        BacktestConfig(risk=RiskConfig(max_positions=3, max_per_sector=1), **FREE),
        sectors={"A": "Banka", "B": "Banka", "C": "Enerji"},
    )
    assert sorted(t.symbol for t in result.trades) == ["A", "C"]


def test_endekse_girmeden_alinmaz():
    from datetime import date

    from helpers import make_bars

    from borsa_asistani.backtest.engine import BacktestConfig, run_backtest
    from borsa_asistani.strategies import STRATEGIES

    universe = {
        "ESKI": make_bars(date(2024, 1, 1), date(2025, 6, 30), 100, 0.2),
        "YENI": make_bars(date(2024, 1, 1), date(2025, 6, 30), 50, 0.5),
    }
    strategy = STRATEGIES["trend"](fast=10, slow=40, momentum=20)
    config = BacktestConfig(start=date(2024, 6, 3))
    free = run_backtest(strategy, universe, config)
    assert {t.symbol for t in free.trades} == {"ESKI", "YENI"}

    limited = run_backtest(
        strategy,
        universe,
        config,
        entry_dates={"YENI": date(2025, 3, 3), "ESKI": date(1990, 1, 1), "YOK": date(2025, 1, 1)},
    )
    assert limited.entry_limited == 1
    yeni = [t for t in limited.trades if t.symbol == "YENI"]
    assert yeni and min(t.entry_date for t in yeni) > date(2025, 3, 3)
