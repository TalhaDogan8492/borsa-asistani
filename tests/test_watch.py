"""Faz 11: gün içi düşüş uyarıları, tekrar etmeme ve isabet."""

import asyncio
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest
from helpers import FakeBot, make_bars
from sqlalchemy import select
from typer.testing import CliRunner

from borsa_asistani import cli
from borsa_asistani.core import clock
from borsa_asistani.core.config import Settings, get_settings
from borsa_asistani.core.markets import Market
from borsa_asistani.data.intraday import IntradaySource
from borsa_asistani.data.models import validate_bars
from borsa_asistani.notify import messages
from borsa_asistani.notify import telegram as tg
from borsa_asistani.portfolio.db import (
    Order,
    OrderSide,
    Portfolio,
    Position,
    PriceAlert,
    Recommendation,
    open_db,
)
from borsa_asistani.portfolio.manager import create_portfolio
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.trading.risk import RiskConfig
from borsa_asistani.watch import rules, service
from borsa_asistani.watch.accuracy import accuracy, ordinary_share, score_alerts
from borsa_asistani.watch.monitor import Monitor

#: Çarşamba; önceki işlem günü salı
DAY = date(2025, 12, 10)
PREVIOUS = date(2025, 12, 9)


def at(hour: int, minute: int = 0, day: date = DAY, tz=clock.BIST_TZ) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)


#: Kontrolün yapıldığı an
CHECK = at(10, 25)


def closes(*prices: float, start: datetime | None = None, step: int = 5) -> pd.Series:
    first = start or at(10)
    index = pd.DatetimeIndex([first + timedelta(minutes=step * i) for i in range(len(prices))])
    return pd.Series([float(p) for p in prices], index=index)


# --- kurallar ------------------------------------------------------------------------


def test_gun_dususu_oynakliga_gore():
    # σ %2 → eşik %4
    assert rules.detect(closes(96.1), 100, 0.02) is None
    drop = rules.detect(closes(96.0), 100, 0.02)
    assert (drop.rule, drop.price, drop.time) == (rules.DAY, 96.0, at(10))
    assert drop.change == pytest.approx(-0.04)
    # sakin hissede taban %3
    assert rules.detect(closes(97.5), 100, 0.005) is None
    assert rules.detect(closes(97.0), 100, 0.005).rule == rules.DAY


def test_hizli_dusus_son_60_dakikaya_bakar():
    # Gün artıda ama bir saat içinde %5 geri verdi (σ %2 → hız eşiği %2,5)
    drop = rules.detect(closes(106, 105, 103, 100.7), 100, 0.02)
    assert drop.rule == rules.FAST
    assert drop.drop == pytest.approx(100.7 / 106 - 1)
    assert drop.change > 0
    # Aynı geri çekilme saatlere yayılınca hızlı düşüş değildir
    assert rules.detect(closes(106, 104.5, 103, 101.5, 100.7, step=60), 100, 0.02) is None


def test_ayni_dusus_yalniz_derinlesince_yeniden():
    # σ %2 → gün eşiği %4, yeni uyarı için son uyarının %2 altı gerekir
    assert rules.detect(closes(95.5), 100, 0.02, last_alert=96) is None
    assert rules.detect(closes(94.1), 100, 0.02, last_alert=96) is None
    drop = rules.detect(closes(94.0), 100, 0.02, last_alert=96)
    assert drop.rule == rules.FURTHER
    assert drop.drop == pytest.approx(94 / 96 - 1)


def test_oynaklik():
    flat = pd.Series([100.0, 102.0] * 40)
    assert rules.daily_sigma(flat) == pytest.approx(0.02, abs=0.002)
    assert rules.daily_sigma(flat.iloc[:20]) == rules.DEFAULT_SIGMA  # veri az
    assert rules.daily_sigma(pd.Series([5.0] * 80)) == rules.DEFAULT_SIGMA  # hiç oynamamış
    assert rules.detect(closes(), 100, 0.02) is None


# --- kaynak --------------------------------------------------------------------------


class FakeYahoo:
    """`Ticker(kod).history(...)`; `data`: Yahoo kodu -> (fiyatlar, temettü, bölünme)."""

    def __init__(self):
        self.data: dict[str, pd.Series] = {}
        self.actions: dict[str, tuple[float, float]] = {}
        self.asked: list[str] = []

    def Ticker(self, code):
        self.asked.append(code)
        return SimpleNamespace(history=lambda **kw: self._history(code))

    def _history(self, code):
        if code not in self.data:
            raise ConnectionError("yok")
        series = self.data[code]
        frame = pd.DataFrame({"Close": series, "Dividends": 0.0, "Stock Splits": 0.0})
        dividend, split = self.actions.get(code, (0.0, 0.0))
        last_day = frame.index.date == frame.index[-1].date()
        first = frame.index[last_day][0]
        frame.loc[first, ["Dividends", "Stock Splits"]] = [dividend, split]
        return frame.tz_convert("UTC")


def test_kaynak_kodlari_ve_saat_dilimi():
    yahoo = FakeYahoo()
    yahoo.data["THYAO.IS"] = closes(300, float("nan"), 301)
    yahoo.actions["THYAO.IS"] = (2.5, 0.0)
    result = IntradaySource(yahoo).fetch(["THYAO", "YOK", "THYAO"], Market.BIST)
    assert sorted(yahoo.asked) == ["THYAO.IS", "YOK.IS"]
    assert list(result) == ["THYAO"]  # alınamayan hisse diğerlerini durdurmaz
    today = result["THYAO"].on(DAY)
    assert list(today) == [300, 301]
    assert today.index[0] == at(10) and today.index[0].utcoffset() == timedelta(hours=3)
    assert result["THYAO"].dividends == {DAY: 2.5}
    assert IntradaySource.ticker("BRK-B", Market.US) == "BRK-B"


# --- izlenecekler ve kontrol ------------------------------------------------------------


@pytest.fixture
def settings():
    return get_settings()


def zigzag(last_day: date, base: float = 100.0) -> pd.DataFrame:
    """Günlük oynaklığı ~%2 olan, son kapanışı tam `base` olan fiyatlar."""
    days = clock.BIST.trading_days(last_day - timedelta(days=400), last_day)
    values = [base if (len(days) - i) % 2 else base * 1.02 for i in range(len(days))]
    return validate_bars(
        pd.DataFrame(
            {
                "date": pd.to_datetime(days),
                "open": values,
                "high": [v + 1 for v in values],
                "low": [v - 1 for v in values],
                "close": values,
                "volume": 1000.0,
            }
        )
    )


@pytest.fixture
def store(settings):
    store = BarStore(settings.data_dir)
    for symbol in ("AAA", "BBB", "CCC"):
        store.write(Market.BIST, symbol, zigzag(PREVIOUS))
    store.write(Market.INDEX, "XU100", zigzag(PREVIOUS, 10_000))
    return store


@pytest.fixture
def open_session(settings):
    return open_db(settings.data_dir / "portfoy.sqlite")


@pytest.fixture
def db(open_session):
    with open_session() as session:
        yield session


def portfolio_with(db, name: str, *symbols: str, market=Market.BIST, last=PREVIOUS) -> Portfolio:
    p = create_portfolio(db, name, "trend", 100_000, RiskConfig(), 0.0015, 0.001, market=market)
    p.last_session = last
    for symbol in symbols:
        p.positions.append(
            Position(
                symbol=symbol,
                shares=10,
                entry_date=date(2025, 11, 3),
                entry_price=80.0,
                cost=800.0,
                mark_date=last,
                mark_price=100.0,
            )
        )
    db.commit()
    return p


def order(symbol: str, side: str) -> Order:
    return Order(symbol=symbol, side=side, reason="sinyal", plan_date=PREVIOUS, budget=1000)


@pytest.fixture
def yahoo():
    fake = FakeYahoo()
    fake.data["XU100.IS"] = closes(10_000, 9_950)
    for symbol in ("AAA", "BBB", "CCC"):
        fake.data[f"{symbol}.IS"] = closes(100, 100)
    return fake


@pytest.fixture
def look(db, store, settings, yahoo):
    """Bir kontrol yapar."""

    def run(now: datetime = CHECK, market: Market = Market.BIST, **kw):
        return service.check(db, store, settings, IntradaySource(yahoo), market, now, **kw)

    return run


def test_izlenenler(db):
    portfolio_with(db, "ana", "AAA", "BBB")
    p = portfolio_with(db, "ikinci", "AAA", "CCC")
    p.orders += [order("CCC", OrderSide.SELL), order("DDD", OrderSide.BUY)]
    rec = portfolio_with(db, "oneri-1", "BBB")
    rec.recommendation = Recommendation(
        horizon="1a", signal_day=PREVIOUS, start=PREVIOUS, due=date(2026, 1, 9)
    )
    done = portfolio_with(db, "oneri-2", "EEE")
    done.recommendation = Recommendation(
        horizon="1h", signal_day=PREVIOUS, start=PREVIOUS, due=PREVIOUS, closed=PREVIOUS
    )
    portfolio_with(db, "abd", "AAPL", market=Market.US)
    db.commit()

    result = service.watched(db, Market.BIST, DAY)
    names = {symbol: [h.portfolio for h in holdings] for symbol, holdings in result.items()}
    # CCC bugün açılışta satıldı, DDD alındı; süresi dolan öneri izlenmez
    assert names == {"AAA": ["ana", "ikinci"], "BBB": ["ana", "oneri-1"], "DDD": ["ikinci"]}
    assert result["DDD"][0].entry_price is None
    assert list(service.watched(db, Market.US, DAY)) == ["AAPL"]


def test_bugun_verilen_onerinin_alislari_yarini_bekler(db):
    p = portfolio_with(db, "oneri-1", last=DAY)  # seans sürerken istendi
    p.orders.append(order("AAA", OrderSide.BUY))
    db.commit()
    assert service.watched(db, Market.BIST, DAY) == {}
    assert list(service.watched(db, Market.BIST, date(2025, 12, 11))) == ["AAA"]


def test_dusus_kaydedilir_ve_tekrarlanmaz(db, look, yahoo):
    portfolio_with(db, "ana", "AAA", "BBB")
    assert look().alerts == []

    yahoo.data["AAA.IS"] = closes(100, 99, 95)
    result = look()
    (alert,) = result.alerts
    assert (alert.symbol, alert.step, alert.rule, alert.price) == ("AAA", 1, "gün", 95)
    assert alert.change == pytest.approx(-0.05)
    assert alert.index_change == pytest.approx(-0.005)
    assert alert.due == date(2025, 12, 17)
    assert (result.watched, result.data_time, result.problem) == (2, at(10, 10), None)

    # Fiyat aynı yerde, biraz aşağıda ya da toparlanıp yeniden aynı yerde: yeni uyarı yok
    for prices in [(95,), (94.5,), (97,), (95,), (93.9,)]:
        yahoo.data["AAA.IS"] = closes(100, *prices)
        assert look().alerts == []
    yahoo.data["AAA.IS"] = closes(100, 92.5)
    (again,) = look().alerts
    assert (again.step, again.rule) == (2, "devam")
    assert look().alerts == []
    assert len(list(db.scalars(select(PriceAlert)))) == 2


def test_ertesi_gun_yeni_uyari_verilebilir(db, look, store, yahoo):
    portfolio_with(db, "ana", "AAA")
    yahoo.data["AAA.IS"] = closes(100, 95)
    assert len(look().alerts) == 1
    tomorrow = date(2025, 12, 11)
    store.write(Market.BIST, "AAA", make_bars(DAY, DAY, 95, 0))
    yahoo.data["AAA.IS"] = closes(90, start=at(10, day=tomorrow))
    (alert,) = look(at(10, 20, day=tomorrow)).alerts
    assert (alert.step, alert.day) == (1, tomorrow)


def test_deneme_kaydetmez(db, look, yahoo):
    portfolio_with(db, "ana", "AAA")
    yahoo.data["AAA.IS"] = closes(95)
    assert len(look(save=False).alerts) == 1
    assert len(look(save=False).alerts) == 1
    assert list(db.scalars(select(PriceAlert))) == []


def test_temettu_ve_bolunme_dusus_sanilmaz(db, look, yahoo):
    portfolio_with(db, "ana", "AAA", "BBB")
    yahoo.data["AAA.IS"] = closes(89, 90)  # 10 TL temettü: yatırımcının kaybı yok
    yahoo.actions["AAA.IS"] = (10.0, 0.0)
    yahoo.data["BBB.IS"] = closes(50, 49.5)  # 1'e 2 bölünme
    yahoo.actions["BBB.IS"] = (0.0, 2.0)
    assert look().alerts == []
    yahoo.data["BBB.IS"] = closes(50, 47)  # bölünme gününde gerçek düşüş
    (alert,) = look().alerts
    assert alert.symbol == "BBB" and alert.change == pytest.approx(-0.06)


def test_bildirilmemis_bolunme_uyari_vermez(db, look, yahoo):
    portfolio_with(db, "ana", "AAA")
    yahoo.data["AAA.IS"] = closes(50, 50)  # BIST'te bir günde %50 düşüş olamaz
    result = look()
    assert result.alerts == [] and result.suspicious == ["AAA"]


def test_depo_gerideyse_gun_ici_onceki_kapanis(db, look, store, yahoo):
    portfolio_with(db, "ana", "AAA")
    store.write(Market.BIST, "AAA", zigzag(date(2025, 12, 5)), replace=True)
    yahoo.data["AAA.IS"] = pd.concat(
        [closes(109, 110, start=at(17, 50, day=PREVIOUS)), closes(104.5)]
    )
    (alert,) = look().alerts
    assert alert.change == pytest.approx(-0.05)
    assert alert.base_close is None


def test_fiyat_gelmezse_sorun(db, look, yahoo):
    portfolio_with(db, "ana", "AAA", "BBB")
    del yahoo.data["AAA.IS"]
    result = look(at(10, 30))
    assert result.missing == ["AAA"] and result.problem is None
    assert "65 dakikadır" in look(at(11, 15)).problem  # son mum 10:05'te başladı
    del yahoo.data["BBB.IS"]
    assert look(at(10, 30)).problem is None  # açılıştan hemen sonra veri gecikmeli gelir
    assert "hiçbirinin" in look(at(11, 15)).problem


def test_portfoy_bossa_aga_cikilmaz(look, yahoo):
    assert look().watched == 0
    assert yahoo.asked == []


@pytest.mark.parametrize(
    ("market", "moment", "expected"),
    [
        (Market.BIST, at(9, 59), False),
        (Market.BIST, at(10), True),
        (Market.BIST, at(18, 30), True),
        (Market.BIST, at(18, 31), False),
        (Market.BIST, at(12, day=date(2025, 12, 13)), False),  # cumartesi
        (Market.BIST, at(14, day=date(2026, 10, 28)), False),  # yarım gün, 12:40'ta kapandı
        (Market.US, at(17), False),
        (Market.US, at(17, 30), True),  # 09:30 New York
        (Market.US, at(0, 10, day=date(2025, 12, 11)), True),  # 16:10 New York
    ],
)
def test_izleme_saatleri(market, moment, expected):
    assert service.is_watch_time(market, moment) is expected


# --- isabet --------------------------------------------------------------------------


def stored_alert(**kw) -> PriceAlert:
    values = {
        "market": "BIST",
        "symbol": "AAA",
        "day": DAY,
        "step": 1,
        "rule": "gün",
        "price": 95.0,
        "change": -0.05,
        "drop": -0.05,
        "base_day": PREVIOUS,
        "base_close": 100.0,
        "data_time": at(11),
        "due": date(2025, 12, 17),
    }
    return PriceAlert(**(values | kw))


def test_uyari_sonucu_kapanislarla_yazilir(db, store):
    alert = stored_alert()
    db.add(alert)
    store.write(Market.BIST, "AAA", make_bars(DAY, date(2025, 12, 16), 94, 0))
    assert score_alerts(db, store, Market.BIST) == 0  # süre dolmadı
    assert alert.after_day == pytest.approx(94 / 95 - 1) and alert.after_due is None
    store.write(Market.BIST, "AAA", make_bars(date(2025, 12, 17), date(2025, 12, 17), 98, 0))
    assert score_alerts(db, store, Market.BIST) == 1
    assert alert.after_due == pytest.approx(98 / 95 - 1)
    assert score_alerts(db, store, Market.BIST) == 0


def test_sonradan_bolunme_uyari_fiyatini_duzeltir(db, store):
    alert = stored_alert()
    db.add(alert)
    # Kaynak bütün geçmişi ikiye böldü: 100 → 50; hisse gerçekte 95'ten 90'a indi
    halves = pd.concat(
        [zigzag(PREVIOUS, 50), make_bars(DAY, date(2025, 12, 17), 45, 0)], ignore_index=True
    )
    store.write(Market.BIST, "AAA", halves, replace=True)
    score_alerts(db, store, Market.BIST)
    assert alert.after_due == pytest.approx(90 / 95 - 1)


def test_isabet_yalniz_ilk_uyarilari_sayar(db, store):
    assert accuracy(db, store, Market.BIST) is None
    db.add_all(
        [
            stored_alert(symbol="AAA", after_day=-0.01, after_due=-0.04),
            stored_alert(symbol="AAA", step=2, after_day=-0.01, after_due=-0.02),
            stored_alert(symbol="BBB", after_day=0.02, after_due=0.03),
            stored_alert(symbol="CCC", after_day=0.01, after_due=0.07),
            stored_alert(symbol="CCC", day=PREVIOUS, after_day=0.01),  # sonucu bekleniyor
            stored_alert(symbol="AAPL", market="ABD", after_due=-0.5),
        ]
    )
    db.commit()
    result = accuracy(db, store, Market.BIST)
    assert (result.count, result.hits) == (3, 1)
    assert result.false_share == pytest.approx(2 / 3)
    assert result.mean_after == pytest.approx(0.02)
    assert result.day_share == pytest.approx(1 / 3)
    assert result.baseline == pytest.approx(0.5, abs=0.01)  # iniş çıkış sırayla


def test_siradan_donem_orani():
    assert ordinary_share(pd.Series(range(100, 200), dtype=float)) == 0
    assert ordinary_share(pd.Series(range(200, 100, -1), dtype=float)) == 1
    assert ordinary_share(pd.Series([1.0, 2.0])) is None


# --- bot -----------------------------------------------------------------------------


@pytest.fixture
def services(open_session, store, settings, yahoo):
    moment = SimpleNamespace(now=at(10, 25))
    monitor = Monitor(open_session, store, settings, IntradaySource(yahoo), lambda: moment.now)
    return SimpleNamespace(
        bot=tg.BotServices(open_db=open_session, store=store, settings=settings, monitor=monitor),
        moment=moment,
    )


def run_job(services, bot) -> None:
    asyncio.run(tg.make_watch_job(services.bot, 1)(SimpleNamespace(bot=bot)))


def test_bot_uyariyi_bir_kez_gonderir(db, services, yahoo):
    p = portfolio_with(db, "ana", "AAA", "BBB")
    p.orders.append(order("CCC", OrderSide.BUY))
    db.commit()
    yahoo.data["AAA.IS"] = closes(100, 95)
    yahoo.data["CCC.IS"] = closes(100, 93)
    bot = FakeBot()
    for _ in range(3):
        run_job(services, bot)
    (message,) = bot.sent
    text = message["text"]
    assert text.index("CCC") < text.index("AAA")  # sert düşen önce
    assert "Borsa İstanbul · 10:05 fiyatı" in text
    assert "XU100 bugün -%0,5" in text and "piyasa geneli" not in text
    assert "<b>AAA</b> 95,00 TL · bugün <b>-%5,0</b>" in text
    assert "ana (alıştan beri +%18,8)" in text
    assert "ana (bugün açılışta alındı)" in text
    assert "Satış sinyali değildir" in text and "%52" in text and "%49" in text
    assert message["disable_notification"] is False


def test_yeniden_baslayan_bot_tekrarlamaz(db, services, store, settings, yahoo, open_session):
    portfolio_with(db, "ana", "AAA")
    yahoo.data["AAA.IS"] = closes(100, 95)
    bot = FakeBot()
    run_job(services, bot)
    services.bot.monitor = Monitor(
        open_session, store, settings, IntradaySource(yahoo), lambda: at(10, 30)
    )
    run_job(services, bot)
    assert len(bot.sent) == 1


def test_gonderilemeyen_uyari_yeniden_denenir(db, services, yahoo):
    portfolio_with(db, "ana", "AAA")
    yahoo.data["AAA.IS"] = closes(100, 95)
    run_job(services, FakeBot(fail=True))
    bot = FakeBot()
    run_job(services, bot)
    run_job(services, bot)
    assert len(bot.sent) == 1
    # Dünden kalan uyarı bugün gönderilmez
    alert = db.scalar(select(PriceAlert))
    alert.sent_at, alert.day = None, PREVIOUS
    db.commit()
    assert service.unsent_alerts(db, Market.BIST, at(10, 30)) == []


def test_gece_uyarisi_sessiz(db, services, store, yahoo):
    store.write(Market.US, "AAPL", zigzag(PREVIOUS))
    portfolio_with(db, "abd", "AAPL", market=Market.US)
    services.moment.now = at(23, 30)  # 15:30 New York
    yahoo.data["AAPL"] = closes(60, start=at(15, 25, tz=clock.NYSE_TZ))
    bot = FakeBot()
    run_job(services, bot)
    (message,) = bot.sent
    assert message["disable_notification"] is True
    assert "15:25 fiyatı (New York)" in message["text"]
    assert "60,00 USD" in message["text"]
    assert "bölünmesinden" in message["text"]  # ABD'de günlük sınır yok: haber verilir ama uyarılır


def test_izleme_sorunu_gunde_bir_kez_bildirilir(db, services, yahoo, monkeypatch):
    portfolio_with(db, "ana", "AAA")
    services.moment.now = at(12)  # son mum 10:05
    bot = FakeBot()
    run_job(services, bot)
    run_job(services, bot)
    assert bot.sent == []  # anlık kopukluk olabilir
    for _ in range(4):
        run_job(services, bot)
    (message,) = bot.sent
    assert "gün içi izleme çalışmıyor" in message["text"]

    # Beklenmeyen hata da botu durdurmaz, ertesi gün yeniden bildirilir
    def broken(*args, **kwargs):
        raise RuntimeError("bozuk")

    monkeypatch.setattr("borsa_asistani.watch.monitor.check", broken)
    services.moment.now = at(12, day=date(2025, 12, 11))
    run_job(services, bot)
    assert "RuntimeError: bozuk" in bot.sent[-1]["text"] and len(bot.sent) == 2


def test_uyarilar_komutu(db, services, yahoo):
    portfolio_with(db, "ana", "AAA", "BBB")
    commands = tg.Commands(services.bot)
    (text,) = commands.uyarilar([])
    assert "2 hisse, henüz kontrol edilmedi" in text
    assert "Henüz uyarı yok." in text and "bir haftası dolan uyarı henüz yok" in text

    yahoo.data["AAA.IS"] = closes(100, 95)
    del yahoo.data["BBB.IS"]
    run_job(services, FakeBot())
    db.add(stored_alert(symbol="CCC", day=PREVIOUS, after_day=-0.01, after_due=-0.02))
    db.commit()
    (text,) = commands.uyarilar([])
    assert "2 hisse, son kontrol 10:25, fiyat saati 10:05" in text
    assert "Fiyatı alınamayan: BBB" in text
    assert "10.12 10:05 <b>AAA</b> 95,00 TL (-%5,0) → sonucu bekleniyor" in text
    assert "gün sonu -%1,0, 1 hafta -%2,0" in text
    assert "1 uyarıdan 1 tanesinde" in text and "yanlış alarm %0" in text

    services.moment.now = at(20)
    assert "2 hisse izlenecek, seans kapalı" in commands.uyarilar([])[0]
    services.bot.monitor = None
    assert "İzleme kapalı" in commands.uyarilar([])[0]


def test_piyasa_geneli_dusus_belirtilir():
    text = messages.price_alerts_text(Market.BIST, [stored_alert(index_change=-0.031)], {})
    assert "düşüş <b>piyasa geneli</b>" in text
    assert messages.price_alerts_text(Market.BIST, [], {}) is None


def test_izleme_isi_yalniz_aciksa_kurulur(services):
    def jobs(bot_services):
        application = tg.build_application("1:a", 1, bot_services, alerts=False)
        return [job.name for job in application.job_queue.jobs()]

    assert "gun-ici-izleme" in jobs(services.bot)
    services.bot.settings = Settings(alert_interval=0)
    assert "gun-ici-izleme" not in jobs(services.bot)
    services.bot.settings, services.bot.monitor = Settings(), None
    assert "gun-ici-izleme" not in jobs(services.bot)
    assert "5 dakikada bir" in tg.schedule_text(None, None, 5)


# --- komut satırı ve günlük döngü ----------------------------------------------------------


def test_cli(db, store, yahoo, monkeypatch):
    portfolio_with(db, "ana", "AAA")
    yahoo.data["AAA.IS"] = closes(100, 95)
    monkeypatch.setattr(IntradaySource, "client", property(lambda self: yahoo))
    monkeypatch.setattr(clock.TradingCalendar, "now", lambda self: at(20).astimezone(self.tz))
    assert "seans kapalı" in CliRunner().invoke(cli.app, ["izle"]).output
    monkeypatch.setattr(clock.TradingCalendar, "now", lambda self: at(10, 25).astimezone(self.tz))
    result = CliRunner().invoke(cli.app, ["izle"])
    assert result.exit_code == 0, result.output
    assert "1 hisse izleniyor, son fiyat saati 10:05" in result.output
    assert "AAA 95,00 TL · bugün -%5,0" in result.output
    assert list(db.scalars(select(PriceAlert))) == []
    result = CliRunner().invoke(cli.app, ["uyarilar"])
    assert result.exit_code == 0 and "Henüz uyarı yok" in result.output
    assert "İzlemeyi bot yapar" in result.output


def test_gunluk_dongu_uyarilari_puanlar(db, store, monkeypatch):
    portfolio_with(db, "ana")
    db.add(stored_alert())
    db.commit()
    store.write(Market.BIST, "AAA", make_bars(DAY, date(2025, 12, 17), 90, 0))
    cli.run_cycle(update=False, market=Market.BIST)
    db.expire_all()
    assert db.scalar(select(PriceAlert)).after_due == pytest.approx(90 / 95 - 1)
