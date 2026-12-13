from datetime import date

import numpy as np
import pandas as pd
import pytest

from borsa_asistani.backtest.engine import BacktestConfig, run_backtest
from borsa_asistani.core import clock
from borsa_asistani.data.models import Market, validate_bars
from borsa_asistani.portfolio.db import OrderStatus, open_db
from borsa_asistani.portfolio.manager import (
    PortfolioError,
    create_portfolio,
    equity_of,
    get_portfolio,
    run_portfolio,
)
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.strategies import STRATEGIES
from borsa_asistani.trading.risk import RiskConfig

SYMBOLS = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF"]
SECTORS = {"AAA": "Banka", "BBB": "Banka", "CCC": "Enerji", "DDD": "Enerji", "EEE": "Gıda"}
COSTS = {"commission_rate": 0.0015, "slippage": 0.001}


def random_bars(
    seed: int, start=date(2024, 1, 1), end=date(2025, 6, 30), calendar=clock.BIST
) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    days = calendar.trading_days(start, end)
    close = 50 * np.exp(np.cumsum(rng.normal(0.0005, 0.02, len(days))))
    open_ = close * np.exp(rng.normal(0, 0.008, len(days)))
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.02, len(days)))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.02, len(days)))
    frame = pd.DataFrame(
        {
            "date": pd.to_datetime(days),
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": 1e6,
        }
    )
    frame.loc[50, ["open", "high", "low", "close"]] = frame.loc[50, "close"]  # kilitli gün
    return validate_bars(frame)


@pytest.fixture
def store(tmp_path):
    store = BarStore(tmp_path / "veri")
    for i, symbol in enumerate(SYMBOLS):
        store.write(Market.BIST, symbol, random_bars(i))
    return store


@pytest.fixture
def db(tmp_path):
    with open_db(tmp_path / "portfoy.sqlite")() as session:
        yield session


@pytest.mark.parametrize(
    ("strategy", "params"),
    [
        ("trend", {"fast": 10, "slow": 40, "momentum": 20}),
        ("donus", {"trend": 50, "rsi_period": 2, "entry_rsi": 15.0, "exit_ma": 5}),
    ],
)
def test_sanal_cuzdan_backtest_ile_birebir_ayni(db, store, strategy, params):
    risk = RiskConfig(max_positions=3, stop_atr=2.0, max_per_sector=1, cooldown_days=3)
    start = date(2024, 9, 2)

    universe = {s: store.read(Market.BIST, s) for s in SYMBOLS}
    result = run_backtest(
        STRATEGIES[strategy](**params),
        universe,
        BacktestConfig(initial_cash=100_000, start=start, risk=risk, **COSTS),
        sectors=SECTORS,
    )

    portfolio = create_portfolio(
        db, "test", strategy, 100_000, risk, strategy_params=params, use_ticks=False, **COSTS
    )
    run_portfolio(db, portfolio, store, clock.previous_trading_day(start), SECTORS)  # ilk plan
    # Günler parça parça işlense de sonuç aynı olmalı
    run_portfolio(db, portfolio, store, date(2024, 12, 31), SECTORS)
    run_portfolio(db, portfolio, store, date(2025, 6, 30), SECTORS)

    snapshots = pd.Series(
        [s.equity for s in portfolio.snapshots[1:]],
        index=pd.to_datetime([s.day for s in portfolio.snapshots[1:]]).astype("datetime64[ns]"),
    )
    pd.testing.assert_series_equal(
        snapshots, result.equity, check_names=False, check_freq=False, rtol=1e-9
    )
    paper = [(t.symbol, t.entry_date, t.exit_date, t.reason) for t in portfolio.trades]
    backtest = [(t.symbol, t.entry_date, t.exit_date, t.reason) for t in result.closed_trades]
    assert sorted(paper) == sorted(backtest)
    assert len(paper) > 3  # senaryo gerçekten işlem üretiyor
    assert {t.reason for t in portfolio.trades} >= {"sinyal"}


def test_ilk_calistirma_yalnizca_plan_yapar(db, store):
    portfolio = create_portfolio(
        db, "p", "trend", 50_000, RiskConfig(), strategy_params={"fast": 10, "slow": 40}, **COSTS
    )
    (report,) = run_portfolio(db, portfolio, store, date(2025, 3, 3))
    assert report.session == date(2025, 3, 3)
    assert report.filled == []
    assert portfolio.cash == 50_000
    assert all(o.status == OrderStatus.PENDING for o in portfolio.orders)
    # aynı gün tekrar çalıştırılırsa hiçbir şey yapılmaz
    assert run_portfolio(db, portfolio, store, date(2025, 3, 3)) == []


def test_verisi_olmayan_gunde_durur(db, store):
    portfolio = create_portfolio(db, "p", "trend", 50_000, RiskConfig(), **COSTS)
    run_portfolio(db, portfolio, store, date(2025, 6, 27))
    reports = run_portfolio(db, portfolio, store, date(2025, 7, 10))  # veri 30 Haziran'da bitiyor
    assert [r.session for r in reports] == [date(2025, 6, 30)]
    assert portfolio.last_session == date(2025, 6, 30)


def test_bedelsiz_pozisyonu_duzeltir(db, store):
    risk = RiskConfig(max_positions=6)
    portfolio = create_portfolio(
        db,
        "p",
        "trend",
        100_000,
        risk,
        strategy_params={"fast": 5, "slow": 10, "momentum": 5},
        use_ticks=False,
        **COSTS,
    )
    run_portfolio(db, portfolio, store, date(2025, 3, 3))
    run_portfolio(db, portfolio, store, date(2025, 3, 14))
    selling = {o.symbol for o in portfolio.pending_orders if o.side == "satış"}
    candidates = [p for p in portfolio.positions if p.symbol not in selling]
    assert candidates, "senaryo satılmayacak en az bir pozisyon açmalı"
    position = candidates[0]
    symbol, shares, entry = position.symbol, position.shares, position.entry_price

    # Kaynak 1'e 1 bedelsiz sonrası tüm geçmişi yarıya düzeltti
    bars = store.read(Market.BIST, symbol)
    bars[["open", "high", "low", "close"]] /= 2
    store.write(Market.BIST, symbol, bars, replace=True)

    (report, *_) = run_portfolio(db, portfolio, store, date(2025, 3, 17))
    assert any(e.kind == "bedelsiz" and symbol in e.message for e in report.events)
    position = next(p for p in portfolio.positions if p.symbol == symbol)
    assert position.shares == shares * 2
    assert position.entry_price == pytest.approx(entry / 2)


def test_olusturma_denetimleri(db):
    create_portfolio(db, "a", "trend", 1000, RiskConfig(), **COSTS)
    with pytest.raises(PortfolioError, match="zaten var"):
        create_portfolio(db, "a", "trend", 1000, RiskConfig(), **COSTS)
    with pytest.raises(PortfolioError, match="Bilinmeyen"):
        create_portfolio(db, "b", "yok", 1000, RiskConfig(), **COSTS)
    with pytest.raises(PortfolioError):
        create_portfolio(db, "c", "trend", 0, RiskConfig(), **COSTS)
    portfolio = get_portfolio(db, "a")
    assert equity_of(portfolio) == 1000


# --- ABD portföyü ------------------------------------------------------------------


def test_abd_portfoyu_kendi_takvimi_ve_para_birimiyle(db, tmp_path):
    """ABD portföyü NYSE takvimiyle işlenir ve backtest ile birebir aynı sonucu verir.

    BIST tatili olan 23 Nisan 2025'te ABD'de işlem var; Kutsal Cuma (18 Nisan) ise
    yalnızca ABD'de tatil. Portföy yanlış takvim kullansaydı değer serisi tutmazdı.
    """
    store = BarStore(tmp_path / "abd")
    for i, symbol in enumerate(SYMBOLS):
        store.write(Market.US, symbol, random_bars(i + 10, calendar=clock.NYSE))
    store.write(Market.BIST, "THYAO", random_bars(99))  # BIST verisi ABD portföyünü etkilemez
    risk = RiskConfig(max_positions=3, stop_atr=2.0, max_per_sector=1, cooldown_days=3)
    params = {"fast": 10, "slow": 40, "momentum": 20}
    costs = {"commission_rate": 0.001, "slippage": 0.0005}
    start = date(2024, 9, 3)

    result = run_backtest(
        STRATEGIES["trend"](**params),
        {s: store.read(Market.US, s) for s in SYMBOLS},
        BacktestConfig(initial_cash=10_000, start=start, risk=risk, market=Market.US, **costs),
        sectors=SECTORS,
    )
    portfolio = create_portfolio(
        db,
        "abd",
        "trend",
        10_000,
        risk,
        strategy_params=params,
        use_ticks=False,
        market=Market.US,
        **costs,
    )
    assert portfolio.currency == "USD"
    run_portfolio(db, portfolio, store, clock.NYSE.previous_trading_day(start), SECTORS)
    run_portfolio(db, portfolio, store, date(2025, 6, 30), SECTORS)

    days = [s.day for s in portfolio.snapshots]
    assert date(2025, 4, 23) in days
    assert date(2025, 4, 18) not in days
    assert all(p.symbol in SYMBOLS for p in portfolio.positions)
    snapshots = pd.Series(
        [s.equity for s in portfolio.snapshots[1:]],
        index=pd.to_datetime(days[1:]).astype("datetime64[ns]"),
    )
    pd.testing.assert_series_equal(
        snapshots, result.equity, check_names=False, check_freq=False, rtol=1e-9
    )
    stops = [e.message for e in portfolio.events if e.kind == "stop"]
    assert stops and all("USD" in m and "TL" not in m for m in stops)


def test_abd_fiyat_adimi_ve_portfoy_piyasasi(db, tmp_path):
    from borsa_asistani.trading.ticks import round_to_tick, tick_size

    assert tick_size(250.0, Market.US) == 0.01
    assert tick_size(0.5, Market.US) == 0.0001
    assert round_to_tick(123.451, up=True, market=Market.US) == 123.46
    assert round_to_tick(123.459, up=False, market=Market.US) == 123.45
    assert round_to_tick(123.451, up=True) == 123.5  # BIST: 100-250 TL arası adım 0,10

    store = BarStore(tmp_path / "abd")
    store.write(Market.US, "AAA", random_bars(1, calendar=clock.NYSE))
    portfolio = create_portfolio(db, "abd", "trend", 10_000, RiskConfig(), market="ABD", **COSTS)
    assert portfolio.market == "ABD"
    (report,) = run_portfolio(db, portfolio, store, date(2025, 3, 3))
    assert (report.currency, report.unit) == ("USD", "adet")
    with pytest.raises(PortfolioError, match="Hisse piyasası değil"):
        create_portfolio(db, "x", "trend", 1, RiskConfig(), market=Market.INDEX, **COSTS)
    bist = create_portfolio(db, "bist", "trend", 1_000, RiskConfig(), **COSTS)
    with pytest.raises(PortfolioError, match="BIST fiyat verisi yok"):
        run_portfolio(db, bist, store, date(2025, 3, 3))


def test_eski_veritabani_yukseltilir(tmp_path):
    import sqlite3

    from borsa_asistani.portfolio.db import Portfolio

    path = tmp_path / "eski.sqlite"
    with open_db(path)() as session:  # güncel şemayla oluştur, sonra sütunu kaldır
        session.add(
            Portfolio(
                name="eski",
                strategy="trend",
                initial_cash=1.0,
                cash=1.0,
                commission_rate=0.0,
                slippage=0.0,
                risk={},
                strategy_params={},
            )
        )
        session.commit()
        session.get_bind().dispose()
    con = sqlite3.connect(path)
    con.execute("ALTER TABLE portfolios DROP COLUMN market")
    con.commit()
    con.close()

    with open_db(path)() as session:
        portfolio = get_portfolio(session, "eski")
        assert portfolio.market == "BIST"
        assert portfolio.currency == "TL"
        session.get_bind().dispose()
