"""Tahmin modelleri (Faz 9): özellikler, sızıntısızlık, deneme, ayar, kayıt ve arayüzler."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from helpers import FakeBot
from typer.testing import CliRunner

from borsa_asistani.backtest.engine import BacktestConfig, run_backtest
from borsa_asistani.core import clock
from borsa_asistani.core.config import get_settings
from borsa_asistani.data.models import Market, validate_bars
from borsa_asistani.forecast import features as ff
from borsa_asistani.forecast import records, service, validation
from borsa_asistani.forecast.calibration import Calibration, fit_calibration
from borsa_asistani.notify import messages
from borsa_asistani.notify import telegram as tg
from borsa_asistani.portfolio.db import Prediction, open_db
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.storage.instruments import save_instruments
from borsa_asistani.strategies.base import Strategy, make_signals
from borsa_asistani.trading.risk import RiskConfig

START, END = date(2018, 1, 2), date(2024, 6, 28)
STOCKS = 24
#: Testlerde hızlı eğitim (gerçekte 300 tur)
ROUNDS = 15


def _frame(days, close: np.ndarray, volume: np.ndarray | float) -> pd.DataFrame:
    return validate_bars(
        pd.DataFrame(
            {
                "date": pd.to_datetime(days),
                "open": close,
                "high": close * 1.01,
                "low": close * 0.99,
                "close": close,
                "volume": volume,
            }
        )
    )


@pytest.fixture(scope="module")
def world():
    """Kalıcı (yavaş değişen) getiri eğilimli hisseler: geçmiş getiri geleceği bir ölçüde
    gösterir, yani öğrenilebilir bir sinyal vardır. Hacim hisseden hisseye farklıdır."""
    rng = np.random.default_rng(11)
    days = clock.BIST.trading_days(START, END)
    n = len(days)
    market = rng.normal(0.0004, 0.01, n)
    bars = {}
    for i in range(STOCKS):
        drift = np.zeros(n)
        shocks = rng.normal(0, 0.00025, n)
        for t in range(1, n):
            drift[t] = 0.995 * drift[t - 1] + shocks[t]
        returns = drift + rng.uniform(0.6, 1.4) * market + rng.normal(0, 0.015, n)
        close = 50 * np.exp(np.cumsum(returns))
        # İşlem hacmi (fiyat × adet) hisse numarasıyla artar: kullanılabilirlik sırası belli
        volume = 5_000_000.0 * (i + 1) * rng.uniform(0.9, 1.1, n) / close
        bars[f"H{i:02d}"] = _frame(days, close, volume)
    factors = {
        key: _frame(days, base * np.exp(np.cumsum(rng.normal(0, 0.01, n))), 0.0)
        for key, base in (("USDTRY", 10.0), ("BRENT", 70.0), ("ALTIN", 1800.0))
    }
    bench = _frame(days, 1000 * np.exp(np.cumsum(market)), 1e9)
    sectors = {s: ("Banka", "Sanayi", "Enerji")[i % 3] for i, s in enumerate(bars)}
    return {"days": days, "bars": bars, "factors": factors, "bench": bench, "sectors": sectors}


@pytest.fixture
def store(world) -> BarStore:
    data_dir = get_settings().data_dir
    store = BarStore(data_dir)
    for symbol, frame in world["bars"].items():
        store.write(Market.BIST, symbol, frame)
    for key, frame in world["factors"].items():
        store.write(Market.FACTOR, key, frame)
    store.write(Market.INDEX, "XU100", world["bench"])
    save_instruments(data_dir, {s: {"sector": x} for s, x in world["sectors"].items()}, Market.BIST)
    return store


def _panel(world, end: date | None = None, entry_dates=None) -> ff.Panel:
    def cut(frame):
        return frame if end is None else frame[frame["date"] <= pd.Timestamp(end)]

    return ff.make_panel(
        Market.BIST,
        {s: cut(b) for s, b in world["bars"].items()},
        cut(world["bench"]),
        {k: cut(f) for k, f in world["factors"].items()},
        world["sectors"],
        entry_dates,
    )


# --- özellikler ------------------------------------------------------------------------


def test_ozellikler_gelecege_bakmaz(world):
    """Bir günün özellikleri, o günden sonraki veri silinince değişmemeli."""
    day = date(2022, 3, 15)
    full = ff.build_features(_panel(world))
    cut = ff.build_features(_panel(world, end=day))
    position_full = int(full.dates.searchsorted(pd.Timestamp(day)))
    position_cut = len(cut.dates) - 1
    assert full.dates[position_full] == cut.dates[position_cut]
    a = full.rows([position_full]).set_index("symbol")
    b = cut.rows([position_cut]).set_index("symbol")
    assert list(a.index) == list(b.index) and len(a) > 0
    for column in full.columns:
        np.testing.assert_allclose(a[column], b[column], rtol=1e-5, atol=1e-7, err_msg=column)


def test_hedefler_ve_hedef_gunu(world):
    fs = ff.build_features(_panel(world))
    position = 600
    rows = fs.rows([position], horizon=21)
    symbol = rows["symbol"].iloc[0]
    close = world["bars"][symbol].set_index("date")["close"]
    bench = world["bench"].set_index("date")["close"]
    start, end = fs.dates[position], fs.dates[position + 21]
    expected = np.log(close[end] / close[start])
    row = rows.iloc[0]
    assert row["getiri"] == pytest.approx(expected)
    assert row["fazla"] == pytest.approx(expected - np.log(bench[end] / bench[start]))
    assert row["hedef_gun"] == end
    # Son günlerin hedefi henüz bilinmiyor
    last = fs.rows([len(fs.dates) - 1], horizon=21)
    assert last["getiri"].isna().all() and last["hedef_gun"].isna().all()


def test_kullanilabilirlik_hacim_ve_endekse_giris(world):
    panel = _panel(world)
    allowed = ff.eligibility(panel)
    late = allowed.iloc[-1]
    # Giriş günü bilinmiyorsa: hacimce üst yarı (hacim hisse numarasıyla artıyor)
    assert late[[f"H{i:02d}" for i in range(12, STOCKS)]].all()
    assert not late[[f"H{i:02d}" for i in range(12)]].any()
    # Giriş günü biliniyorsa: o günden önce kullanılmaz, sonra kullanılır
    entry = {s: date(2021, 1, 4) for s in world["bars"]}
    allowed = ff.eligibility(_panel(world, entry_dates=entry))
    assert not allowed.loc[allowed.index < "2021-01-04"].any().any()
    assert allowed.loc["2021-06-01"].all()
    fs = ff.build_features(_panel(world, entry_dates=entry))
    rows = fs.rows(np.arange(len(fs.dates)))
    assert rows["date"].min() >= pd.Timestamp("2021-01-04")


def test_kayan_beta_en_kucuk_karelerle_ayni():
    rng = np.random.default_rng(3)
    x = pd.Series(rng.normal(0, 0.01, 400))
    y = pd.DataFrame({"a": 1.5 * x + rng.normal(0, 0.005, 400)})
    y.iloc[100:110] = np.nan  # işlem görmeyen günler sayılmaz
    beta, resid = ff.rolling_beta(y, x, window=250, minimum=120)
    window = slice(150, 400)
    mask = y["a"].iloc[window].notna()
    xs, ys = x.iloc[window][mask], y["a"].iloc[window][mask]
    slope, intercept = np.polyfit(xs, ys, 1)
    assert beta["a"].iloc[-1] == pytest.approx(slope, rel=1e-6)
    assert np.sqrt(resid["a"].iloc[-1]) == pytest.approx(
        np.std(ys - slope * xs - intercept), rel=1e-3
    )


# --- seçim, strateji, motor ------------------------------------------------------------


def test_secim_esik_sira_ve_sektor_siniri():
    probabilities = pd.Series({"A": 0.7, "B": 0.69, "C": 0.68, "D": 0.67, "E": 0.66, "F": 0.4})
    sectors = {"A": "X", "B": "X", "C": "X", "D": "X", "E": "Y"}
    assert validation.select(probabilities, sectors, top_n=10, sector_limit=3) == [
        "A",
        "B",
        "C",
        "E",
    ]
    assert validation.select(probabilities, {}, top_n=2) == ["A", "B"]
    assert validation.select(probabilities, {}, minimum=0.95) == []


class AlwaysHold(Strategy):
    name = "hep"
    title = "Hep tut"
    description = "test"

    def signals(self, bars):
        return make_signals(bars, pd.Series(True, index=bars.index), bars["close"])


def test_motor_uygun_olmayan_hisseyi_almaz_eldekini_tutar():
    days = clock.BIST.trading_days(date(2024, 1, 2), date(2024, 3, 29))
    closes = np.linspace(10, 12, len(days))
    universe = {s: _frame(days, closes, 1e6) for s in ("A", "B", "C")}
    eligible = pd.DataFrame(True, index=pd.to_datetime(days), columns=["A", "B", "C"])
    eligible["C"] = False  # hiç alınamaz
    eligible.loc[eligible.index > pd.Timestamp(days[5]), "B"] = False  # alındıktan sonra
    config = BacktestConfig(start=days[1], risk=RiskConfig(max_positions=3))
    result = run_backtest(AlwaysHold(), universe, config, eligible=eligible)
    held = {t.symbol for t in result.trades}
    assert held == {"A", "B"}
    assert all(t.exit_date is None for t in result.trades)  # B satılmadı


def test_model_stratejisi_yenileme_arasinda_tutar():
    days = clock.BIST.trading_days(date(2024, 1, 2), date(2024, 2, 29))
    stamps = pd.to_datetime(days)
    picks = {stamps[0]: {"A": 0.7}, stamps[10]: {"B": 0.6}}
    strategy = validation.ModelSelection(picks, "1h")
    frames = {s: _frame(days, np.full(len(days), 10.0), 1e6) for s in ("A", "B")}
    signals = strategy.universe_signals(frames)
    a, b = signals["A"].set_index("date"), signals["B"].set_index("date")
    assert a["hold"].iloc[:10].all() and not a["hold"].iloc[10:].any()
    assert not b["hold"].iloc[:10].any() and b["hold"].iloc[10:].all()
    assert a["score"].iloc[5] == pytest.approx(0.7)
    with pytest.raises(TypeError):
        strategy.signals(frames["A"])


# --- ayar (kalibrasyon) ----------------------------------------------------------------


def test_ayar_olasiligi_ve_araligi_duzeltir():
    rng = np.random.default_rng(5)
    n = 20_000
    true_p = rng.uniform(0.3, 0.6, n)
    won = rng.uniform(size=n) < true_p
    overconfident = np.clip(true_p + 0.2, 0.01, 0.99)  # hep iyimser
    realized = rng.normal(0, 0.1, n)
    frame = pd.DataFrame(
        {
            "olasilik": overconfident,
            "fazla": np.where(won, 0.01, -0.01),
            "getiri": realized,
            "alt": np.expm1(-0.05),  # çok dar bant
            "orta": 0.0,
            "ust": np.expm1(0.05),
        }
    )
    calibration = fit_calibration(frame)
    adjusted = calibration.apply(frame)

    def brier(p):
        return np.mean((p - won) ** 2)

    assert brier(adjusted["olasilik"]) < brier(frame["olasilik"]) - 0.02
    assert calibration.band > 1.5
    inside = (np.expm1(realized) >= adjusted["alt"]) & (np.expm1(realized) <= adjusted["ust"])
    assert inside.mean() == pytest.approx(0.8, abs=0.01)
    # Sıralama değişmez
    assert (np.argsort(adjusted["olasilik"]) == np.argsort(frame["olasilik"])).all()
    # Az veriyle ayar yapılmaz
    assert fit_calibration(frame.head(100)) == Calibration()


# --- deneme ----------------------------------------------------------------------------


def test_deneme_egitime_test_donemi_sizdirmaz(world, monkeypatch):
    fs = ff.build_features(_panel(world))
    seen = []
    real_fit = validation.fit

    def spy(rows, horizon, columns, **kwargs):
        seen.append(rows["hedef_gun"].max())
        return real_fit(rows, horizon, columns, **kwargs)

    monkeypatch.setattr(validation, "fit", spy)
    predictions = validation.walk_forward(fs, "1a", start=date(2022, 1, 1), rounds=ROUNDS)
    years = sorted(predictions["date"].dt.year.unique())
    assert years == [2022, 2023, 2024]
    for year, last_target in zip(years, seen, strict=True):
        assert last_target < pd.Timestamp(year, 1, 1)
    # Her yıl yalnız önceki yılların sonucu kesinleşmiş tahminleriyle ayarlanır: ilk yıl ham
    first = predictions[predictions["date"].dt.year == 2022]
    np.testing.assert_allclose(first["olasilik"], first["ham_olasilik"], rtol=1e-9)
    later = predictions[predictions["date"].dt.year == 2024]
    assert not np.allclose(later["olasilik"], later["ham_olasilik"])


def test_deneme_sinyali_bulur(world):
    """Gerçek bir sinyal varken model yazı-turadan iyi sıralamalı."""
    fs = ff.build_features(_panel(world))
    predictions = validation.walk_forward(fs, "1a", start=date(2022, 1, 1), rounds=60)
    result = validation.accuracy(predictions)
    assert result.auc > 0.55
    assert result.ic > 0.05
    assert result.count == predictions["fazla"].notna().sum()


def test_olcut_iki_sarti_birden_ister():
    from borsa_asistani.backtest.metrics import SeriesStats

    trend = SeriesStats(0.2, 0.1, -0.3, 0.2, 1.0)
    assert validation.passes(SeriesStats(0.3, 0.12, -0.25, 0.2, 1.2), trend)
    assert not validation.passes(SeriesStats(0.3, 0.12, -0.35, 0.2, 1.2), trend)  # düşüş
    assert not validation.passes(SeriesStats(0.3, 0.12, -0.2, 0.2, 0.9), trend)  # Sharpe


# --- eğitim, günlük tahmin, kayıt ---------------------------------------------------------


@pytest.fixture
def trained(store):
    settings = get_settings()
    models = service.train_market(
        store, settings, Market.BIST, start=date(2023, 1, 1), rounds=ROUNDS
    )
    return SimpleNamespace(store=store, settings=settings, models=models)


def test_egitim_kaydeder_ve_yukler(trained):
    models = trained.models
    assert set(models.models) == set(ff.HORIZONS) == set(models.evaluations)
    loaded = service.load_models(trained.settings.data_dir, Market.BIST)
    assert set(loaded.models) == set(ff.HORIZONS)
    model = loaded.models["1a"]
    assert model.calibration.rows > 0  # görülmemiş dönem tahminleriyle ayarlandı
    assert model.trained_until <= END
    evaluation = loaded.evaluations["1a"]
    assert evaluation.start.startswith("2023-01")
    assert evaluation.passed == validation.passes(evaluation.model, evaluation.trend)
    assert loaded.approved("1a") == evaluation.passed
    assert not service.needs_training(trained.settings.data_dir, Market.BIST)
    later = datetime.now(UTC) + timedelta(days=service.RETRAIN_DAYS + 1)
    assert service.needs_training(trained.settings.data_dir, Market.BIST, now=later)
    assert service.needs_training(trained.settings.data_dir, Market.US)


def test_tek_sure_yeniden_egitilince_digerleri_kalir(trained):
    before = service.load_models(trained.settings.data_dir, Market.BIST)
    service.train_market(
        trained.store,
        trained.settings,
        Market.BIST,
        horizons=["1h"],
        start=date(2023, 1, 1),
        rounds=ROUNDS,
    )
    after = service.load_models(trained.settings.data_dir, Market.BIST)
    assert set(after.models) == set(ff.HORIZONS)
    assert after.models["3a"].created_at == before.models["3a"].created_at
    assert after.models["1h"].created_at > before.models["1h"].created_at


def test_gunluk_tahmin_kaydeder_ve_puanlar(trained, world):
    settings, store = trained.settings, trained.store
    session = open_db(settings.data_dir / "portfoy.sqlite")
    with session() as db:
        result = service.daily_forecast(store, settings, db, Market.BIST)
        assert result.day == END
        assert result.recorded == 12 * len(ff.HORIZONS)  # hacimce üst yarı × süre
        again = service.daily_forecast(store, settings, db, Market.BIST)
        assert again.recorded == 0  # aynı gün tekrar kaydedilmez
        item = db.query(Prediction).filter_by(horizon="1h").first()
        assert item.due == records.due_date(clock.BIST, END, 5)
        assert item.approved == trained.models.approved("1h")
        assert 0 < item.probability < 1 and item.low <= item.mid <= item.high

    # Bir hafta sonrası verisi gelince 1 haftalık tahminler puanlanır
    extra = clock.BIST.trading_days(END + timedelta(days=1), END + timedelta(days=12))
    for symbol, frame in world["bars"].items():
        last = frame["close"].iloc[-1]
        growth = 1.10 if symbol == "H20" else 1.0
        store.write(Market.BIST, symbol, _frame(extra, np.full(len(extra), last * growth), 1e6))
    bench_last = world["bench"]["close"].iloc[-1]
    store.write(Market.INDEX, "XU100", _frame(extra, np.full(len(extra), bench_last * 1.02), 1e9))
    with session() as db:
        scored = records.score(db, store, Market.BIST, "XU100")
        assert scored == 12  # yalnızca 1 haftalıklar
        item = db.query(Prediction).filter_by(horizon="1h", symbol="H20").one()
        assert item.realized == pytest.approx(0.10)
        assert item.excess == pytest.approx(1.10 / 1.02 - 1)
        live = {x.horizon: x for x in records.live_accuracy(db, Market.BIST)}
        assert live["1h"].scored == 12 and live["1h"].pending == 0
        assert live["1a"].scored == 0 and live["1a"].pending == 12
        assert records.score(db, store, Market.BIST, "XU100") == 0  # tekrar puanlanmaz


def test_tahmin_gunu_cogunlugun_verisi_olan_gun():
    valid = np.ones((30, 10), dtype=bool)
    valid[-1, 2:] = False  # son gün yalnız 2 hissenin verisi var
    assert service.prediction_position(valid) == 28
    assert service.prediction_position(np.ones((5, 4), dtype=bool)) == 4


# --- mesajlar ve arayüzler -------------------------------------------------------------


def _fake_models(passed: bool) -> service.MarketModels:
    from borsa_asistani.backtest.metrics import SeriesStats

    stats = SeriesStats(0.5, 0.1, -0.3, 0.2, 1.4 if passed else 0.4)
    trend = SeriesStats(0.4, 0.08, -0.35, 0.2, 1.0)
    accuracy = validation.Accuracy(100, 0.55, 0.6, 0.5, 0.05, 0.24, 0.8)
    evaluation = validation.Evaluation(
        "1a", "2020-01-02", "2026-12-16", stats, trend, None, accuracy, passed
    )
    return service.MarketModels(
        Market.BIST,
        models={"1a": object()},
        evaluations={"1a": evaluation},
        trained_at=datetime(2026, 12, 12, tzinfo=UTC),
    )


def _prediction(**changes) -> Prediction:
    values = dict(
        market="BIST",
        symbol="THYAO",
        horizon="1a",
        day=date(2026, 12, 16),
        due=date(2027, 1, 15),
        probability=0.58,
        low=-0.06,
        mid=0.02,
        high=0.11,
        approved=True,
        model_until=date(2026, 11, 13),
    )
    return Prediction(**{**values, **changes})


def test_mesajlar_olcutu_gecmeyeni_gostermez():
    shown = messages.forecast_text("THYAO", Market.BIST, [_prediction()], _fake_models(True))
    assert "%58" in shown and "+%11,0" in shown and "1 ay" in shown
    hidden = messages.forecast_text("THYAO", Market.BIST, [_prediction()], _fake_models(False))
    assert "%58" not in hidden and "ölçütü geçmedi" in hidden
    assert "10 durumdan 8" in shown and "10 durumdan 8" not in hidden and "/tahmin" in hidden
    assert "kayıtlı tahmin yok" in messages.forecast_text(
        "THYAO", Market.BIST, [], _fake_models(True)
    )

    status = messages.forecast_status_text(Market.BIST, _fake_models(False), [])
    assert "geçmedi" in status and "kullanılmıyor" in status and "0,55" in status
    empty = messages.forecast_status_text(Market.BIST, service.MarketModels(Market.BIST), [])
    assert "Henüz model eğitilmedi" in empty and "borsa model train -m BIST" in empty
    live = records.LiveAccuracy("1a", False, 40, 10, 0.55, 0.48, 0.53, 0.79)
    status = messages.forecast_status_text(Market.BIST, _fake_models(False), [live])
    assert "40 sonuçlandı, 10 bekliyor" in status and "%55" in status


def test_telegram_tahmin_komutu(trained):
    session = open_db(trained.settings.data_dir / "portfoy.sqlite")
    with session() as db:
        service.daily_forecast(trained.store, trained.settings, db, Market.BIST)
    services = tg.BotServices(open_db=session, store=trained.store, settings=trained.settings)
    commands = tg.Commands(services)
    [status] = commands.tahmin([])
    assert "Tahmin modelleri" in status and "Sharpe" in status
    [text] = commands.tahmin(["H20"])
    assert "H20 · tahmin" in text and "1 hafta" in text
    assert "veri yok" in commands.tahmin(["YOKKOD"])[0]
    assert "Kullanım" in commands.tahmin(["???"])[0]


def test_haftalik_egitim_isi(store):
    settings = get_settings()
    session = open_db(settings.data_dir / "portfoy.sqlite")
    calls = []

    def train(market):
        calls.append(market)
        return service.train_market(store, settings, market, start=date(2023, 1, 1), rounds=5)

    services = tg.BotServices(open_db=session, store=store, settings=settings, train=train)
    job = tg.make_training_job(services, 1)
    bot = FakeBot()
    asyncio.run(job(SimpleNamespace(bot=bot)))
    assert calls == [Market.BIST]  # ABD verisi yok
    assert "Tahmin modelleri" in bot.sent[0]["text"]
    asyncio.run(job(SimpleNamespace(bot=bot)))
    assert calls == [Market.BIST]  # model yeni: tekrar eğitilmez

    application = tg.build_application("123:ABC", 1, services)
    assert "model-egitimi" in {j.name for j in application.job_queue.jobs()}


def test_cli_model_ve_tahmin(trained):
    from borsa_asistani.cli import app

    runner = CliRunner()
    result = runner.invoke(app, ["run", "--no-update"])
    assert result.exit_code == 0, result.output
    assert "Tahmin (2024-06-28)" in result.output
    result = runner.invoke(app, ["model", "status", "-m", "BIST"])
    assert result.exit_code == 0 and "Sharpe" in result.output
    result = runner.invoke(app, ["tahmin", "H20", "--hepsi"])
    assert result.exit_code == 0, result.output
    assert "Tüm süreler" in result.output and "olasılık" in result.output
    assert runner.invoke(app, ["tahmin", "YOK"]).exit_code == 1
    assert runner.invoke(app, ["model", "train", "-s", "5y"]).exit_code != 0
