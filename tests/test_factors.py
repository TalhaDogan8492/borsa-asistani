"""Etken analizi (Faz 8): model, ayrıştırma, olaylar, `/neden` ve web bölümü."""

import re
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from typer.testing import CliRunner

from borsa_asistani.analysis import factors as fa
from borsa_asistani.analysis.explain import explain
from borsa_asistani.core import clock
from borsa_asistani.core.config import get_settings
from borsa_asistani.data.events import EARNINGS, KAP, Event
from borsa_asistani.data.macro import MacroValue, update_macro
from borsa_asistani.data.models import Market, validate_bars
from borsa_asistani.notify import messages
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.storage.instruments import save_instruments

START, END = date(2024, 6, 3), date(2025, 12, 31)
#: Sentetik hissenin gerçek hassasiyetleri
TRUE_MARKET, TRUE_SECTOR, TRUE_FX = 1.2, 0.8, 0.5
#: Hissede etkenlerle açıklanamayan büyük sıçrama (olay günü)
JUMP_DAY = date(2025, 12, 10)
JUMP = 0.08


def _bars(days: list[date], log_returns: np.ndarray, base: float = 100.0) -> pd.DataFrame:
    close = base * np.exp(np.cumsum(log_returns))
    return validate_bars(
        pd.DataFrame(
            {
                "date": pd.to_datetime(days),
                "open": close,
                "high": close * 1.01,
                "low": close * 0.99,
                "close": close,
                "volume": 1_000_000.0,
            }
        )
    )


@pytest.fixture
def world():
    """Bilinen hassasiyetlerle üretilmiş piyasa, sektör, kur ve hisse getirileri."""
    rng = np.random.default_rng(7)
    days = clock.BIST.trading_days(START, END)
    n = len(days)
    market = rng.normal(0.0004, 0.012, n)
    sector_shock = rng.normal(0, 0.008, n)
    fx = rng.normal(0.0008, 0.005, n)
    oil = rng.normal(0, 0.02, n)
    noise = rng.normal(0, 0.006, n)
    stock = 0.0002 + TRUE_MARKET * market + TRUE_SECTOR * sector_shock + TRUE_FX * fx + noise
    stock[days.index(JUMP_DAY)] += JUMP
    peers = {f"P{i}": market + sector_shock + rng.normal(0, 0.004, n) for i in range(3)}
    return {"days": days, "market": market, "fx": fx, "oil": oil, "stock": stock, "peers": peers}


@pytest.fixture
def store(world) -> BarStore:
    """Dünyayı depoya yazar: hisse, sektördeki diğer hisseler, XU100 ve etkenler."""
    data_dir = get_settings().data_dir
    store = BarStore(data_dir)
    days = world["days"]
    store.write(Market.BIST, "THYAO", _bars(days, world["stock"]))
    for name, returns in world["peers"].items():
        store.write(Market.BIST, name, _bars(days, returns))
    store.write(Market.INDEX, "XU100", _bars(days, world["market"], 9000))
    store.write(Market.FACTOR, "USDTRY", _bars(days, world["fx"], 30))
    store.write(Market.FACTOR, "BRENT", _bars(days, world["oil"], 80))
    sectors = {s: {"sector": "Ulaştırma"} for s in ["THYAO", *world["peers"]]}
    save_instruments(data_dir, sectors, Market.BIST)
    return store


def _no_events(data_dir, market, symbol):
    return []


def _jump_event(data_dir, market, symbol):
    return [
        Event(datetime(2025, 12, 10, 9, 30), KAP, "Özel Durum <Açıklaması>", "https://kap/1"),
        Event(datetime(2025, 12, 5, 9, 30), KAP, "Pay Alım Satım Bildirimi"),
        Event(datetime(2026, 3, 1, 18, 30), EARNINGS, "Bilanço (beklenen)"),
    ]


# --- model -------------------------------------------------------------------------------


def test_model_bilinen_hassasiyetleri_bulur(store):
    result = explain(
        store, get_settings().data_dir, "THYAO", Market.BIST, "XU100", fetch_events=_no_events
    )
    model = result.model
    assert model is not None and model.observations == fa.ESTIMATION_DAYS
    assert model.beta(fa.MARKET) == pytest.approx(TRUE_MARKET, abs=0.1)
    assert model.beta(fa.SECTOR) == pytest.approx(TRUE_SECTOR, abs=0.15)
    assert model.beta("USDTRY") == pytest.approx(TRUE_FX, abs=0.2)
    assert model.beta("BRENT") == pytest.approx(0, abs=0.05)
    assert model.r_squared > 0.7
    significant = {e.key for e in model.exposures if e.significant}
    assert {fa.MARKET, fa.SECTOR, "USDTRY"} <= significant
    assert "BRENT" not in significant


def test_katkilar_toplam_degisime_esit(store, world):
    result = explain(
        store, get_settings().data_dir, "THYAO", Market.BIST, "XU100", fetch_events=_no_events
    )
    assert list(result.attributions) == list(fa.WINDOWS)
    month = result.attributions["1a"]
    assert month.days == 21 and month.end == END
    expected = np.expm1(world["stock"][-21:].sum())
    assert month.total == pytest.approx(expected)
    assert sum(p.value for p in month.parts) == pytest.approx(month.total)
    assert [p.key for p in month.parts][-1] == fa.SPECIFIC
    # piyasanın katkısı ≈ β × piyasanın penceredeki getirisi
    market_part = next(p for p in month.parts if p.key == fa.MARKET)
    scale = month.total / world["stock"][-21:].sum()
    assert market_part.value == pytest.approx(
        result.model.beta(fa.MARKET) * world["market"][-21:].sum() * scale, rel=1e-6
    )


def test_olay_gunundeki_sicrama_sirkete_ozel_ve_onemli(store):
    result = explain(
        store,
        get_settings().data_dir,
        "THYAO",
        Market.BIST,
        "XU100",
        fetch_events=_jump_event,
        now=lambda: datetime(2026, 1, 2, 10, 0),
    )
    jump, other = result.events
    assert jump.session == JUMP_DAY and jump.significant
    assert jump.abnormal == pytest.approx(np.expm1(JUMP), abs=0.03)
    assert not other.significant
    assert result.next_earnings.moment.date() == date(2026, 3, 1)
    # sıçrama ayın şirkete özel kısmında
    assert result.attributions["1a"].specific > 0.03


def test_veri_yetersizse_model_yok(store):
    data_dir = get_settings().data_dir
    days = clock.BIST.trading_days(date(2025, 10, 1), END)
    store.write(Market.BIST, "YENI", _bars(days, np.full(len(days), 0.001)))
    result = explain(store, data_dir, "YENI", Market.BIST, "XU100", fetch_events=_no_events)
    assert result.model is None and not result.attributions
    assert "en az" in result.note
    assert explain(store, data_dir, "YOK", Market.BIST, "XU100", fetch_events=None) is None


def test_kiyaslama_yoksa_aciklama(store):
    result = explain(
        store, get_settings().data_dir, "THYAO", Market.BIST, "YOKENDEKS", fetch_events=None
    )
    assert result.model is None and "YOKENDEKS" in result.note


def test_sektor_icin_en_az_iki_hisse():
    days = pd.DatetimeIndex(pd.to_datetime(clock.BIST.trading_days(START, date(2024, 7, 31))))
    one = {"A": pd.Series(np.linspace(10, 12, len(days)), index=days)}
    assert fa.sector_close(one, days) is None
    two = {**one, "B": pd.Series(np.linspace(20, 22, len(days)), index=days)}
    level = fa.sector_close(two, days)
    assert level.iloc[0] != level.iloc[0]  # ilk gün getiri yok
    assert level.iloc[-1] > 100


def test_duzey_etkeni_fark_olarak_girer():
    days = pd.DatetimeIndex(pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"]))
    stock = pd.Series([10.0, 11.0, 12.0], index=days)
    market = fa.FactorInput(fa.MARKET, "Piyasa", pd.Series([100.0, 101.0, 102.0], index=days))
    # faiz hafta sonu da yayımlanmış: son bilinen değer kullanılır
    rates = pd.Series(
        [4.0, 4.2, 4.5, 4.4],
        index=pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-04", "2025-01-06"]),
    )
    frame = fa.build_returns(stock, market, [fa.FactorInput("FAIZ", "Faiz", rates, "change")])
    assert frame["FAIZ"].round(6).tolist() == [0.2, 0.2]


# --- mesaj, bot, web, komut satırı ------------------------------------------------------------


def test_neden_mesaji(store):
    data_dir = get_settings().data_dir
    update_macro(
        data_dir,
        Market.BIST,
        fetch=lambda: [
            MacroValue("TCMB_FAIZ", "TCMB politika faizi", 36.0, date(2025, 10, 23), 37.0),
            MacroValue(
                "TR_TUFE", "TÜFE (yıllık)", 30.08, date(2025, 11, 1), 29.77, "aylık %1,11", True
            ),
        ],
    )
    result = explain(
        store,
        data_dir,
        "THYAO",
        Market.BIST,
        "XU100",
        fetch_events=_jump_event,
        now=lambda: datetime(2026, 1, 2),
    )
    text = messages.why_text(result, "1a")
    assert "Piyasa (XU100)" in text and "Sektör (Ulaştırma)" in text and "Şirkete özel" in text
    assert "<pre>" in text and "Son 1 ay" in text
    assert "Özel Durum &lt;Açıklaması&gt;" in text and 'href="https://kap/1"' in text
    assert "⚠️" in text
    assert "TCMB politika faizi: %36 (23.10.2025, önceki %37)" in text
    assert "TÜFE (yıllık): %30,08 (11.2025, önceki %29,77, aylık %1,11)" in text
    assert "Sonraki bilanço: 01.03.2026" in text
    assert "anlamlı değil" in text  # Brent
    for part in messages.split_message(text):
        assert len(part) <= messages.MESSAGE_LIMIT

    week = messages.why_text(result, "1h")
    assert "Son 1 hafta" in week and "Özel Durum" not in week  # olay haftadan önce


def test_telegram_neden(store):
    from borsa_asistani.notify import telegram as tg
    from borsa_asistani.portfolio.db import open_db

    settings = get_settings()
    services = tg.BotServices(
        open_db=open_db(settings.data_dir / "portfoy.sqlite"),
        store=store,
        settings=settings,
        fetch_events=None,
    )
    commands = tg.Commands(services)
    assert "Kullanım" in commands.neden([])[0]
    assert "Kullanım" in commands.neden(["THYAO", "5y"])[0]
    assert "kayıtlı veri yok" in commands.neden(["YOK"])[0]
    [text] = commands.neden(["thyao", "3a"])
    assert "Son 3 ay" in text and "THYAO" in text
    assert "neden" in dict(tg.COMMANDS)


def test_cli_neden(store):
    from borsa_asistani.cli import app

    runner = CliRunner()
    result = runner.invoke(app, ["neden", "THYAO", "--sure", "1h"])
    assert result.exit_code == 0, result.output
    assert "Son 1 hafta" in result.output and "Şirkete özel" in result.output
    assert not re.search(r"</?(b|i|pre|a)\b", result.output)
    assert runner.invoke(app, ["neden", "THYAO", "-s", "2y"]).exit_code != 0
    assert runner.invoke(app, ["neden", "YOK"]).exit_code == 1


def test_web_etkenler(store):
    from fastapi.testclient import TestClient

    from borsa_asistani.portfolio.db import open_db
    from borsa_asistani.web.app import create_app

    settings = get_settings()
    app = create_app(
        settings,
        auth=False,
        store=store,
        session_factory=open_db(settings.data_dir / "portfoy.sqlite"),
        fetch_events=_jump_event,
    )
    client = TestClient(app)
    page = client.get("/hisse/THYAO")
    assert page.status_code == 200
    assert 'hx-get="/hisse/THYAO/etkenler?piyasa=BIST"' in page.text

    part = client.get("/hisse/THYAO/etkenler?piyasa=BIST")
    assert part.status_code == 200
    html = part.text
    assert "Toplam değişim" in html and "Şirkete özel" in html
    assert "Son 3 ay" in html and "%1 → " in html
    assert "Özel Durum &lt;Açıklaması&gt;" in html and "⚠️" in html
    assert client.get("/hisse/YOK/etkenler").status_code == 404


def test_gun_ici_tarih_saat_ayrimi():
    """Seans kapanışından sonraki olay ertesi işlem gününe yansır (hafta sonu atlanır)."""
    from borsa_asistani.data.events import session_of

    assert session_of(datetime(2025, 12, 10, 9, 30), clock.BIST) == date(2025, 12, 10)
    assert session_of(datetime(2025, 12, 12, 18, 30), clock.BIST) == date(2025, 12, 15)
    assert session_of(datetime(2025, 12, 13, 11, 0), clock.BIST) == date(2025, 12, 15)
    assert session_of(datetime(2025, 12, 10, 16, 5), clock.NYSE) == date(2025, 12, 11)
    assert session_of(datetime(2025, 12, 10, 8, 0), clock.NYSE) == date(2025, 12, 10)


def test_pencereler():
    # pencere uzunlukları sabit: değişirse mesaj ve şablon başlıkları da güncellenmeli
    assert fa.WINDOWS == {"1g": 1, "1h": 5, "1a": 21, "3a": 63}
    assert set(fa.WINDOW_TITLES) == set(fa.WINDOWS)
    assert timedelta(days=560) > timedelta(days=(fa.ESTIMATION_DAYS + 63) * 7 / 5)
