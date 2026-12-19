"""Faz 10: bütçe ve süreye göre öneri, sanal izleme ve isabet."""

import asyncio
from datetime import date, datetime, time
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from helpers import FakeBot, make_bars
from typer.testing import CliRunner

from borsa_asistani import cli
from borsa_asistani.core import clock
from borsa_asistani.core.config import get_settings
from borsa_asistani.core.markets import Market
from borsa_asistani.forecast.service import MarketModels
from borsa_asistani.notify import messages
from borsa_asistani.notify import telegram as tg
from borsa_asistani.portfolio.db import OrderStatus, Portfolio, open_db
from borsa_asistani.portfolio.manager import (
    MarketCache,
    create_portfolio,
    list_portfolios,
    list_recommendations,
    run_portfolio,
)
from borsa_asistani.recommend import service
from borsa_asistani.recommend.request import Request, RequestError, parse_amount, parse_request
from borsa_asistani.recommend.service import (
    RecommendationError,
    build,
    hit_rate,
    outcomes,
    recommend,
)
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.storage.instruments import save_instruments
from borsa_asistani.trading.risk import RiskConfig

START = date(2024, 6, 3)
END = date(2026, 3, 31)
#: Çarşamba akşamı: 10 Aralık 2025 kapanışı kesinleşmiş
EVENING = datetime(2025, 12, 10, 20, 0, tzinfo=clock.BIST_TZ)


def bars_until(bars: pd.DataFrame, day: date) -> pd.DataFrame:
    return bars[bars["date"] <= pd.Timestamp(day)].reset_index(drop=True)


@pytest.fixture
def settings():
    return get_settings()


@pytest.fixture
def store(settings):
    """Yükselen 5 hisse (momentum sırası A1 > A2 > ... ), düşen 1 hisse ve endeks."""
    store = BarStore(settings.data_dir)
    for i, step in enumerate([0.9, 0.7, 0.5, 0.3, 0.2], 1):
        store.write(Market.BIST, f"A{i}", make_bars(START, END, 100, step))
    store.write(Market.BIST, "DUSEN", make_bars(START, END, 900, -0.5))
    store.write(Market.INDEX, "XU100", make_bars(START, END, 1000, 0.5))
    return store


@pytest.fixture
def db(settings):
    with open_db(settings.data_dir / "portfoy.sqlite")() as session:
        yield session


# --- istek ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("50000 TL 3a", (50_000, Market.BIST, "3a")),
        ("50.000 tl 3 ay", (50_000, Market.BIST, "3a")),
        ("2000 USD 1a", (2_000, Market.US, "1a")),
        ("2,000.50 usd 1ay", (2_000.5, Market.US, "1a")),
        ("50 bin TL 1 hafta", (50_000, Market.BIST, "1h")),
        ("50 BİN TL 1 HAFTALIK", (50_000, Market.BIST, "1h")),
        ("1,5 milyon try 3 aylık", (1_500_000, Market.BIST, "3a")),
        ("1500$ 1h", (1_500, Market.US, "1h")),
        ("750 dolar 3A", (750, Market.US, "3a")),
    ],
)
def test_istek_okunur(text, expected):
    assert parse_request(text) == Request(*expected)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "50000",
        "50000 TL",
        "TL 3a",
        "50000 EUR 3a",
        "50000 TL 2a",
        "0 TL 3a",
        "-5 TL 3a",
        "1.2.3 TL 1a",
        "9999999999 TL 1a",
        "50000 TL 3a ve şimdi al",
        "50000 TL 13a",
    ],
)
def test_gecersiz_istek(text):
    with pytest.raises(RequestError):
        parse_request(text)


def test_tutar_bicimleri():
    values = {"50000": 50_000, "50.000": 50_000, "1.250,50": 1_250.5, "1,000": 1_000}
    values |= {"1.5": 1.5, "1,5": 1.5, "1.000.000": 1_000_000, "1250.5": 1_250.5}
    for text, value in values.items():
        assert parse_amount(text) == value


# --- önerinin hazırlanması --------------------------------------------------------------


def test_trend_sirasiyla_ve_tam_lot(store, settings):
    advice = build(store, settings, Market.BIST, 50_000, "1a", EVENING)
    assert [p.symbol for p in advice.picks] == ["A1", "A2", "A3", "A4", "A5"]  # DUSEN yok
    assert advice.signal_day == date(2025, 12, 10)
    for pick in advice.picks:
        assert isinstance(pick.shares, int) and pick.shares >= 1
        assert pick.amount <= 5_000 == pick.budget  # hisse başına en fazla %10
        assert (
            pick.close
            == store.read(Market.BIST, pick.symbol, end=advice.signal_day)["close"].iloc[-1]
        )
    assert advice.leftover == pytest.approx(50_000 - sum(p.amount for p in advice.picks))


def test_risk_kurallari_sanal_cuzdanla_ayni():
    """`/oner` ile `borsa portfolio create` varsayılanları ayrışmasın."""
    assert RiskConfig(stop_atr=cli.DEFAULT_STOP_ATR, max_per_sector=cli.DEFAULT_SECTOR_LIMIT) == (
        service.RISK
    )


def test_sektor_siniri(store, settings):
    save_instruments(settings.data_dir, {f"A{i}": {"sector": "Enerji"} for i in (1, 2, 3, 4)})
    advice = build(store, settings, Market.BIST, 50_000, "1a", EVENING)
    assert [p.symbol for p in advice.picks] == ["A1", "A2", "A3", "A5"]


def test_paya_sigmayan_hisse_atlanir(store, settings):
    # A1 ~446 TL, A2 ~370 TL: hisse başına 350 TL'ye sığmaz
    advice = build(store, settings, Market.BIST, 3_500, "1a", EVENING)
    assert [p.symbol for p in advice.picks] == ["A3", "A4", "A5"]
    assert advice.too_expensive == ["A1", "A2"]
    text = messages.advice_text(advice, MarketModels(Market.BIST))
    assert "Paya sığmadığı için atlananlar: A1, A2" in text


def test_gelecegi_gormez(store, settings):
    """Depoda sonraki günler olsa da öneri yalnızca o ana kadarki veriye bakar."""
    advice = build(store, settings, Market.BIST, 50_000, "1a", EVENING)
    for symbol in store.symbols(Market.BIST):
        bars = store.read(Market.BIST, symbol)
        store.write(Market.BIST, symbol, bars_until(bars, date(2025, 12, 10)), replace=True)
    assert build(store, settings, Market.BIST, 50_000, "1a", EVENING) == advice


@pytest.mark.parametrize(
    ("moment", "signal_day", "start", "entry"),
    [
        # akşam, veri kesinleşmiş: ertesi açılış
        (datetime(2025, 12, 10, 20, 0), date(2025, 12, 10), date(2025, 12, 10), date(2025, 12, 11)),
        # seans sürerken: sinyal dünden, alış bugünün GEÇMİŞ açılışından değil yarından
        (datetime(2025, 12, 10, 11, 0), date(2025, 12, 9), date(2025, 12, 10), date(2025, 12, 11)),
        # açılıştan önce: bugünün açılışı yakalanır
        (datetime(2025, 12, 10, 8, 0), date(2025, 12, 9), date(2025, 12, 9), date(2025, 12, 10)),
        # cumartesi
        (datetime(2025, 12, 13, 12, 0), date(2025, 12, 12), date(2025, 12, 12), date(2025, 12, 15)),
    ],
)
def test_alis_istekten_sonraki_ilk_acilista(store, settings, db, moment, signal_day, start, entry):
    moment = moment.replace(tzinfo=clock.BIST_TZ)
    advice = recommend(db, store, settings, Market.BIST, 50_000, "1h", moment)
    assert (advice.signal_day, advice.start, advice.entry) == (signal_day, start, entry)
    assert len(clock.trading_days(start, advice.due)) - 1 == 5
    [item] = list_recommendations(db)
    run_portfolio(db, item.portfolio, store, entry)
    assert {p.entry_date for p in item.portfolio.positions} == {entry}


def test_eski_veriyle_oneri_verilmez(store, settings):
    for symbol in store.symbols(Market.BIST):
        bars = store.read(Market.BIST, symbol)
        store.write(Market.BIST, symbol, bars_until(bars, date(2025, 12, 8)), replace=True)
    advice = build(store, settings, Market.BIST, 50_000, "1a", EVENING)
    assert advice.stale_sessions == 2
    assert "2 işlem günü geride" in messages.advice_text(advice, MarketModels(Market.BIST))
    with pytest.raises(RecommendationError, match="geride"):
        build(store, settings, Market.BIST, 50_000, "1a", EVENING.replace(day=19))
    with pytest.raises(RecommendationError, match="verisi yok"):
        build(store, settings, Market.US, 50_000, "1a", EVENING)


def test_yarim_guncellemede_cogunlugun_gunu(store, settings):
    """Yalnızca bir hissenin verisi yeniyse sıralama o günden yapılmaz."""
    for symbol in store.symbols(Market.BIST):
        if symbol != "A5":
            bars = store.read(Market.BIST, symbol)
            store.write(Market.BIST, symbol, bars_until(bars, date(2025, 12, 9)), replace=True)
    advice = build(store, settings, Market.BIST, 50_000, "1a", EVENING)
    assert advice.signal_day == date(2025, 12, 9) and len(advice.picks) == 5


# --- izleme ---------------------------------------------------------------------------


def test_ayni_oneri_iki_kez_sayilmaz(store, settings, db):
    first = recommend(db, store, settings, Market.BIST, 50_000, "1a", EVENING)
    again = recommend(db, store, settings, Market.BIST, 50_000, "1a", EVENING)
    assert (first.name, first.repeated) == ("oneri-1", False)
    assert (again.name, again.repeated) == ("oneri-1", True)
    other = recommend(db, store, settings, Market.BIST, 40_000, "1a", EVENING)
    assert other.name == "oneri-2"
    assert len(list_recommendations(db)) == 2


def test_hisse_yoksa_portfoy_acilmaz(settings, db):
    store = BarStore(settings.data_dir)
    store.write(Market.BIST, "DUSEN", make_bars(START, END, 900, -0.5))
    advice = recommend(db, store, settings, Market.BIST, 50_000, "1a", EVENING)
    assert advice.picks == [] and advice.name is None
    assert list_recommendations(db) == []
    text = messages.advice_text(advice, MarketModels(Market.BIST))
    assert "nakitte kalmayı" in text and "Sanal portföy" not in text


def test_sure_dolunca_kapanir_ve_puanlanir(store, settings, db):
    advice = recommend(db, store, settings, Market.BIST, 50_000, "1a", EVENING)
    [item] = list_recommendations(db)
    portfolio = item.portfolio
    assert outcomes(db, store, settings)[0].started is False
    reports = run_portfolio(db, portfolio, store, END)

    assert reports[-1].session == advice.due == item.closed and reports[-1].finished
    assert len(reports) == 21
    assert portfolio.positions == [] and portfolio.pending_orders == []
    assert {t.reason for t in portfolio.trades} == {"süre"}
    assert all(t.entry_date == advice.entry for t in portfolio.trades)
    # Muhasebe: nakit = başlangıç + işlemlerin kâr/zararı; son değer de bu
    assert portfolio.cash == pytest.approx(50_000 + sum(t.pnl for t in portfolio.trades))
    assert portfolio.snapshots[-1].equity == pytest.approx(portfolio.cash)
    assert any("süresi doldu" in e.message for e in portfolio.events)
    # Artık işlenmez ve günlük döngünün listesinde yoktur
    assert run_portfolio(db, portfolio, store, END) == []
    assert list_portfolios(db, include_recommendations=True) == []

    [outcome] = outcomes(db, store, settings)
    hits = hit_rate([outcome])
    closes = store.read(Market.INDEX, "XU100").set_index("date")["close"]
    index = closes[pd.Timestamp(advice.due)] / closes[pd.Timestamp(advice.start)] - 1
    assert outcome.finished and outcome.benchmark == "XU100"
    assert outcome.stats.benchmark_return == pytest.approx(index)
    assert hits.count == 1 and hits.profitable == 1 and hits.compared == 1
    assert hits.beat_benchmark == int(outcome.stats.total_return > index)


def test_trendi_bozulan_satilir_yerine_alinmaz(store, settings, db):
    # A1 alıştan sonra çöküyor; A6 ise öneriden sonra trende giriyor (alınmamalı)
    bars = store.read(Market.BIST, "A1")
    fallen = bars["date"] > pd.Timestamp(2025, 12, 16)
    bars.loc[fallen, ["open", "high", "low", "close"]] *= 0.4
    store.write(Market.BIST, "A1", bars, replace=True)

    recommend(db, store, settings, Market.BIST, 50_000, "3a", EVENING)
    [item] = list_recommendations(db)
    portfolio = item.portfolio
    store.write(Market.BIST, "A6", make_bars(START, END, 100, 1.5))
    reports = run_portfolio(db, portfolio, store, date(2025, 12, 31))

    [trade] = portfolio.trades
    assert trade.symbol == "A1" and trade.reason == "sinyal"
    assert trade.exit_date == date(2025, 12, 18)  # 17'sinde bozuldu, ertesi açılışta satıldı
    assert sorted(p.symbol for p in portfolio.positions) == ["A2", "A3", "A4", "A5"]
    buys = [o for o in portfolio.orders if o.side == "alış"]
    assert len(buys) == 5  # yalnızca öneri anındakiler
    [event] = portfolio.events
    assert "A1: trend bozuldu" in event.message and event.day == date(2025, 12, 17)
    text = messages.daily_report([r for r in reports if r.session == date(2025, 12, 17)])[0]
    assert "satış <b>A1</b>: sonraki açılışta" in text


def test_satilamayan_hissenin_uyarisi_tekrarlanmaz(store, settings, db):
    """Taban kilidinde satış ertesi güne kalır; her gün yeniden uyarı gelmez."""
    bars = store.read(Market.BIST, "A1")
    bars.loc[bars["date"] > pd.Timestamp(2025, 12, 16), ["open", "high", "low", "close"]] *= 0.4
    locked = bars["date"].isin(pd.to_datetime(["2025-12-18", "2025-12-19"]))
    for column in ("open", "high", "low"):
        bars.loc[locked, column] = bars.loc[locked, "close"]
    store.write(Market.BIST, "A1", bars, replace=True)
    recommend(db, store, settings, Market.BIST, 50_000, "3a", EVENING)
    [item] = list_recommendations(db)
    run_portfolio(db, item.portfolio, store, date(2025, 12, 31))
    [trade] = item.portfolio.trades
    assert trade.exit_date == date(2025, 12, 22)
    assert len([e for e in item.portfolio.events if "trend bozuldu" in e.message]) == 1


def test_sure_sonunda_kilitli_hisse_kilitli_fiyattan_satilmis_sayilmaz(store, settings, db):
    """Gerçek örnek: ASTOR, Eylül 2026 (süre taban kilidindeyken doldu, ertesi gün -%9 açıldı)."""
    advice = recommend(db, store, settings, Market.BIST, 50_000, "1h", EVENING)
    bars = store.read(Market.BIST, "A2")
    due = bars["date"] == pd.Timestamp(advice.due)
    after = bars["date"] > pd.Timestamp(advice.due)
    for column in ("open", "high", "low"):
        bars.loc[due, column] = bars.loc[due, "close"]
    bars.loc[after, ["open", "high", "low", "close"]] *= 0.9
    store.write(Market.BIST, "A2", bars, replace=True)

    [item] = list_recommendations(db)
    portfolio = item.portfolio
    run_portfolio(db, portfolio, store, advice.due)
    assert item.closed is None and [p.symbol for p in portfolio.positions] == ["A2"]
    assert "A2 kilitli" in portfolio.events[-1].message

    reports = run_portfolio(db, portfolio, store, END)
    following = clock.trading_days(advice.due, END)[1]
    assert item.closed == following == reports[-1].session and len(reports) == 1
    trade = next(t for t in portfolio.trades if t.symbol == "A2")
    opening = bars.set_index("date").loc[pd.Timestamp(following), "open"]
    assert trade.reason == "süre" and trade.exit_date == following
    assert trade.exit_price == pytest.approx(opening * 0.999, abs=0.5)
    assert portfolio.cash == pytest.approx(50_000 + sum(t.pnl for t in portfolio.trades))


def test_kilitli_hisse_alinamaz_ve_yazilir(store, settings, db):
    bars = store.read(Market.BIST, "A2")
    day = bars["date"] == pd.Timestamp(2025, 12, 11)
    bars.loc[day, ["open", "high", "low"]] = bars.loc[day, "close"].iloc[0]
    store.write(Market.BIST, "A2", bars, replace=True)
    recommend(db, store, settings, Market.BIST, 50_000, "1a", EVENING)
    [item] = list_recommendations(db)
    run_portfolio(db, item.portfolio, store, date(2025, 12, 15))
    cancelled = [o for o in item.portfolio.orders if o.status == OrderStatus.CANCELLED]
    assert [o.symbol for o in cancelled] == ["A2"]
    text = messages.recommendations_text(outcomes(db, store, settings), None)
    assert "Alınamayan: A2" in text and "Elde: " in text


def test_onbellek_sonucu_degistirmez(store, settings, db, monkeypatch):
    for amount in (50_000, 40_000):
        recommend(db, store, settings, Market.BIST, amount, "1h", EVENING)
    first, second = (r.portfolio for r in list_recommendations(db))
    reads = []
    original = BarStore.read
    monkeypatch.setattr(
        BarStore, "read", lambda self, *a, **k: reads.append(a) or original(self, *a, **k)
    )
    cache = MarketCache()
    run_portfolio(db, first, store, date(2025, 12, 15), cache=cache)
    once = len(reads)
    run_portfolio(db, second, store, date(2025, 12, 15), cache=cache)
    assert len(reads) == once  # tablolar yeniden okunmadı
    assert [p.symbol for p in first.positions] == [p.symbol for p in second.positions]
    # Farklı piyasa/strateji eski tabloyu almaz
    donus = create_portfolio(db, "d", "donus", 10_000, RiskConfig(), 0.0015, 0.001)
    run_portfolio(db, donus, store, date(2025, 12, 15), cache=cache)
    assert len(reads) == 2 * once


def test_elle_acilmis_ayni_adli_portfoy(store, settings, db):
    create_portfolio(db, "oneri-1", "trend", 10_000, RiskConfig(), 0.0015, 0.001)
    advice = recommend(db, store, settings, Market.BIST, 50_000, "1a", EVENING)
    assert advice.name == "oneri-2"
    assert [p.name for p in list_portfolios(db)] == ["oneri-1"]


def test_eski_veritabaninda_tablo_olusur(settings, store):
    import sqlite3

    path = settings.data_dir / "portfoy.sqlite"
    with open_db(path)() as session:
        create_portfolio(session, "trend", "trend", 10_000, RiskConfig(), 0.0015, 0.001)
        session.get_bind().dispose()
    con = sqlite3.connect(path)
    con.execute("DROP TABLE recommendations")  # Faz 9 sürümünün veritabanı
    con.commit()
    con.close()
    with open_db(path)() as session:
        assert [p.name for p in list_portfolios(session)] == ["trend"]
        recommend(session, store, settings, Market.BIST, 50_000, "1a", EVENING)
        assert len(list_recommendations(session)) == 1
        session.get_bind().dispose()


# --- mesajlar ve bot --------------------------------------------------------------------


@pytest.fixture
def services(store, settings, monkeypatch):
    monkeypatch.setattr(
        clock.TradingCalendar, "now", lambda self: EVENING.astimezone(self.tz), raising=True
    )
    for symbol, step in [("AAPL", 0.4), ("MSFT", 0.3)]:
        store.write(Market.US, symbol, make_bars(START, END, 100, step, clock.NYSE))
    store.write(Market.INDEX, "SPY", make_bars(START, END, 500, 0.3, clock.NYSE))
    return tg.BotServices(
        open_db=open_db(settings.data_dir / "portfoy.sqlite"), store=store, settings=settings
    )


def test_oner_neye_dayandigini_acikca_yazar(services):
    [text] = tg.Commands(services).oner(["50000", "TL", "3a"])
    assert "Öneri · oneri-1" in text and "50.000 TL · 3 ay" in text
    assert "trend stratejisinden</b> geliyor" in text
    assert "başarı ölçütünü geçmediği için kullanılmıyor" in text
    assert "BIST'te trend stratejisi 2020'den beri endeksi belirgin şekilde geçmedi" in text
    assert "%38,1" in text and "XU100 %37,7" in text
    assert "Süre hisse seçimini değiştirmez" in text
    assert "3 aylık öneri verilseydi XU100'ü geçme oranı <b>%54</b>" in text
    assert "yatırım tavsiyesi değildir" in text
    assert len(text) < messages.MESSAGE_LIMIT


def test_oner_abd(services):
    [text] = tg.Commands(services).oner(["5000", "USD", "1", "ay"])
    assert "ABD (NYSE/NASDAQ)" in text and "Adet" in text and "AAPL" in text
    assert "trend stratejisinden</b> geliyor" in text
    assert "başarı ölçütünü geçmediği için kullanılmıyor" in text
    assert "BIST'te ise aynı strateji endeksi belirgin şekilde geçmedi" in text
    assert " TL" not in text


def test_model_gecerse_yanlis_bilgi_verilmez(store, settings):
    advice = build(store, settings, Market.BIST, 50_000, "1a", EVENING)
    models = SimpleNamespace(approved=lambda horizon: True)
    text = messages.advice_text(advice, models)
    assert "ölçütünü geçmediği için" not in text
    assert "kullanılmadı" in text and "trend stratejisinden üretiliyor" in text


def test_oner_hatali_istekler(services):
    commands = tg.Commands(services)
    assert "Kullanım: /oner &lt;tutar&gt;" in commands.oner([])[0]
    assert "Süre 1h" in commands.oner(["50000", "TL", "2a"])[0]
    assert "anlaşılamadı" in commands.oner(["<b>", "TL", "3a"])[0]
    with services.open_db() as db:
        assert list_recommendations(db) == []


def test_onerilerim_ve_diger_komutlar(services, store):
    commands = tg.Commands(services)
    assert "Henüz öneri yok" in commands.onerilerim([])[0]
    commands.oner(["50000", "TL", "1h"])
    commands.oner(["50000", "TL", "3a"])
    [text] = commands.onerilerim([])
    assert "henüz süresi dolan öneri yok" in text and "Alış sonraki açılışta: A1" in text
    # Öneriler portföy listesini doldurmaz; bekleyen emirleri ise görünür
    [text] = commands.portfoy([])
    assert "izlenen 2 öneri" in text and "Henüz portföy yok" in text
    assert "oneri-1" in commands.portfoy(["oneri-1"])[0]
    assert "oneri-2" in commands.sinyaller([])[0]
    assert commands.performans([]) == ["Henüz portföy yok."]

    with services.open_db() as db:
        for item in list_recommendations(db):
            run_portfolio(db, item.portfolio, store, date(2025, 12, 31))
    [text] = commands.onerilerim([])
    assert "İsabet (1 sonuçlanan öneri): 1/1 kazandırdı" in text
    assert "İzlenen (1)" in text and "Sonuçlanan (1)" in text
    assert "Endeksi geçen" in text and "puan" in text and "Elde: A1" in text
    assert "Öneri" not in commands.sinyaller([])[0]
    assert "oneri-2" in commands.hisse(["A1"])[0]  # öneride tutulan hisse


def test_gunluk_raporda_oneriler_tek_mesaj(services, store):
    commands = tg.Commands(services)
    for amount in ("50000", "60000"):
        commands.oner([amount, "TL", "1h"])
    with services.open_db() as db:
        create_portfolio(db, "trend", "trend", 100_000, RiskConfig(), 0.0015, 0.001)
    cache = MarketCache()
    with services.open_db() as db:
        reports = [
            r
            for p in list_portfolios(db, include_recommendations=True)
            for r in run_portfolio(db, p, store, date(2025, 12, 11), cache=cache)
        ]
        bot = FakeBot()
        asyncio.run(tg.deliver(tg.TelegramSender(bot, 1), db, reports))
    trend, tracked = (m["text"] for m in bot.sent)
    assert trend.startswith("📊 <b>trend</b>")
    assert tracked.startswith("🎯 <b>Öneriler</b>")
    assert "oneri-1" in tracked and "oneri-2" in tracked and "süre sonu 17.12.2025" in tracked
    assert "alış <b>A1</b>" in tracked


def test_bot_oneri_komutlarini_tanir(services):
    names = {name for name, _ in tg.COMMANDS}
    assert {"oner", "onerilerim"} <= names
    assert "/oner " in messages.HELP and "/onerilerim" in messages.HELP


# --- komut satırı ve web ------------------------------------------------------------------


def test_cli(services):
    runner = CliRunner()
    result = runner.invoke(cli.app, ["oner", "50000", "TL", "1h"])
    assert result.exit_code == 0, result.output
    assert "oneri-1" in result.output and "<b>" not in result.output
    assert runner.invoke(cli.app, ["oner", "50000", "TL"]).exit_code == 2
    result = runner.invoke(cli.app, ["onerilerim"])
    assert "İzlenen (1)" in result.output
    result = runner.invoke(cli.app, ["portfolio", "list"])
    assert "1 öneri portföyü" in result.output
    # Günlük döngü öneriyi de işler (veri EVENING'e kadar kesin: yeni gün yok)
    result = runner.invoke(cli.app, ["run", "--no-update", "--no-notify", "-m", "BIST"])
    assert "[oneri-1] güncel" in result.output
    result = runner.invoke(cli.app, ["portfolio", "delete", "oneri-1", "-y"])
    assert result.exit_code == 0
    with services.open_db() as db:
        assert list_recommendations(db) == [] and db.query(Portfolio).count() == 0


def test_web_ve_saglik(services, store):
    from borsa_asistani.web.app import create_app

    commands = tg.Commands(services)
    commands.oner(["50000", "TL", "1h"])
    commands.oner(["50000", "TL", "3a"])
    client = TestClient(create_app(services.settings, auth=False))
    page = client.get("/").text
    assert "Öneriler" in page and "alış bekliyor" in page and "Henüz portföy yok" not in page

    with services.open_db() as db:
        for item in list_recommendations(db):
            run_portfolio(db, item.portfolio, store, date(2026, 3, 2))
    page = client.get("/").text
    assert "17.12.2025 kapandı" in page and "bitiyor" in page
    page = client.get("/portfoy/oneri-1").text
    assert "süresi doldu ve kapatıldı" in page
    assert "oneri-1" in client.get("/sinyaller").text


def test_saglik_biten_oneriyi_geride_saymaz(services, store, monkeypatch):
    from borsa_asistani.web import app as web_app

    commands = tg.Commands(services)
    commands.oner(["50000", "TL", "1h"])
    commands.oner(["50000", "TL", "3a"])
    with services.open_db() as db:
        for item in list_recommendations(db):
            run_portfolio(db, item.portfolio, store, date(2026, 1, 15))
    seen = []
    monkeypatch.setattr(web_app, "lagging_sessions", lambda rows: seen.extend(rows) or 0)
    client = TestClient(web_app.create_app(services.settings, auth=False))
    assert client.get("/saglik").status_code == 200
    assert seen == [("BIST", date(2026, 1, 15))]  # yalnızca süresi dolmamış öneri


def test_son_acilmis_seans():
    def at(day, hour, minute=0):
        return datetime.combine(day, time(hour, minute), tzinfo=clock.BIST_TZ)

    wednesday = date(2025, 12, 10)
    assert clock.BIST.last_opened_session(at(wednesday, 9, 59)) == date(2025, 12, 9)
    assert clock.BIST.last_opened_session(at(wednesday, 10)) == wednesday
    assert clock.BIST.last_opened_session(at(date(2025, 12, 14), 15)) == date(2025, 12, 12)
    # New York'ta henüz açılmadı (17:00 İstanbul = 09:00 New York)
    assert clock.NYSE.last_opened_session(at(wednesday, 17)) == date(2025, 12, 9)
