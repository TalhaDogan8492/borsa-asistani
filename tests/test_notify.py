import asyncio
from datetime import date, time
from types import SimpleNamespace

import pytest
from helpers import FakeBot, make_bars
from telegram.ext import ApplicationHandlerStop

from borsa_asistani.core import clock
from borsa_asistani.core.config import Settings, get_settings
from borsa_asistani.data.models import Market
from borsa_asistani.notify import messages
from borsa_asistani.notify import telegram as tg
from borsa_asistani.portfolio.db import Event, Order, OrderSide, Trade, open_db
from borsa_asistani.portfolio.manager import (
    SessionReport,
    create_portfolio,
    get_portfolio,
    run_portfolio,
    unnotified_events,
)
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.trading.risk import RiskConfig

CHAT_ID = 4242


# --- saf biçimlendirme ------------------------------------------------------------


def _order(side, symbol, **kw):
    return Order(symbol=symbol, side=side, reason="sinyal", plan_date=date(2026, 12, 7), **kw)


def _report(day, **kw) -> SessionReport:
    base = {"equity": 102_000.0, "cash": 20_000.0, "previous_equity": 100_000.0}
    base.update(kw)
    return SessionReport(portfolio="trend", session=day, initial_cash=100_000.0, **base)


def test_gunluk_rapor_tek_gun():
    report = _report(
        date(2026, 12, 8),
        positions=3,
        filled=[
            _order(
                OrderSide.BUY, "THYAO", shares=120, fill_price=310.25, fill_date=date(2026, 12, 8)
            )
        ],
        closed=[
            Trade(
                symbol="ASELS",
                entry_date=date(2026, 11, 1),
                entry_price=80,
                exit_date=date(2026, 12, 8),
                exit_price=84,
                shares=50,
                cost=4000,
                proceeds=4200,
                pnl=200,
                return_pct=0.05,
                reason="sinyal",
            )
        ],
        cancelled=[_order(OrderSide.BUY, "GARAN", note="nakit yetersiz")],
        planned=[_order(OrderSide.BUY, "KCHOL", budget=10_000), _order(OrderSide.SELL, "SISE")],
    )
    [text] = messages.daily_report([report])
    assert "<b>trend</b> · 08.12.2026" in text
    assert "102.000 TL" in text and "günlük +%2,0" in text and "toplam +%2,0" in text
    assert "3 pozisyon" in text
    assert "alış <b>THYAO</b> 120 lot @ 310,25" in text
    assert "✅ <b>ASELS</b>: 200 TL (+%5,0, sinyal)" in text
    assert "GARAN: nakit yetersiz" in text
    assert "alış <b>KCHOL</b> (~10.000 TL)" in text
    assert "satış <b>SISE</b>" in text


def test_gunluk_rapor_birden_cok_gun_ve_portfoy():
    reports = [
        _report(date(2026, 12, 7), equity=101_000.0),
        _report(date(2026, 12, 8), equity=99_000.0, previous_equity=101_000.0),
        SessionReport(
            portfolio="donus",
            session=date(2026, 12, 8),
            equity=50_000,
            previous_equity=50_000,
            initial_cash=50_000,
        ),
    ]
    trend, donus = messages.daily_report(reports)
    assert "07.12.2026 – 08.12.2026 (2 gün)" in trend
    assert "dönem -%1,0" in trend
    assert "Yeni emir yok." in donus


def test_abd_raporu_dolar_ve_adet():
    report = _report(
        date(2026, 12, 8),
        market=Market.US,
        filled=[
            _order(OrderSide.BUY, "AAPL", shares=7, fill_price=231.5, fill_date=date(2026, 12, 8))
        ],
        planned=[_order(OrderSide.BUY, "BRK-B", budget=1_000)],
    )
    [text] = messages.daily_report([report])
    assert "<b>trend</b> · ABD · 08.12.2026" in text
    assert "102.000 USD" in text and "TL" not in text
    assert "alış <b>AAPL</b> 7 adet @ 231,50" in text
    assert "alış <b>BRK-B</b> (~1.000 USD)" in text


def test_html_kacirilir():
    report = SessionReport(
        portfolio="<b>kötü</b>&", session=date(2026, 12, 8), equity=1, previous_equity=1
    )
    [text] = messages.daily_report([report])
    assert "&lt;b&gt;kötü&lt;/b&gt;&amp;" in text


def test_uyarilar():
    assert messages.alerts([]) is None
    event = Event(day=date(2026, 12, 8), kind="stop", message="THYAO stop ile satıldı <x>")
    text = messages.alerts([("trend", event)])
    assert "🛑 <b>trend</b> · 08.12.2026" in text
    assert "&lt;x&gt;" in text


def test_isaretli_yuzde():
    assert messages.signed_pct(0.012) == "+%1,2"
    assert messages.signed_pct(-0.005) == "-%0,5"
    assert messages.signed_pct(0.0) == "%0,0"
    assert messages.signed_pct(None) == "—"


def test_mesaj_bolme():
    assert messages.split_message("kısa") == ["kısa"]
    text = "\n\n".join(f"paragraf {i} " + "x" * 50 for i in range(20))
    parts = messages.split_message(text, limit=200)
    assert all(len(p) <= 200 for p in parts)
    assert "".join(parts).replace("\n", "") == text.replace("\n", "")
    long_line = "y" * 450
    parts = messages.split_message(long_line, limit=200)
    assert [len(p) for p in parts] == [200, 200, 50]


# --- ayarlar ve yetki --------------------------------------------------------------


def test_telegram_bilgileri(monkeypatch):
    assert tg.credentials(Settings()) is None
    assert tg.credentials(Settings(telegram_bot_token="", telegram_chat_id="")) is None
    with pytest.raises(tg.TelegramConfigError, match="hem"):
        tg.credentials(Settings(telegram_bot_token="abc"))
    with pytest.raises(tg.TelegramConfigError, match="sayı"):
        tg.credentials(Settings(telegram_bot_token="abc", telegram_chat_id="@kanal"))
    assert tg.credentials(Settings(telegram_bot_token="abc", telegram_chat_id=" -100123 ")) == (
        "abc",
        -100123,
    )


def _update(chat_id, text="/yardim"):
    replies = []

    async def reply_text(text, **kwargs):
        replies.append(text)

    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id),
        effective_user=SimpleNamespace(id=1, username="biri"),
        effective_message=SimpleNamespace(text=text, reply_text=reply_text),
        replies=replies,
    )


def test_yalnizca_izinli_sohbete_yanit(caplog):
    guard = tg.make_guard(CHAT_ID)
    asyncio.run(guard(_update(CHAT_ID), None))  # izinli: sessizce geçer
    with pytest.raises(ApplicationHandlerStop):
        asyncio.run(guard(_update(999), None))
    assert "Yetkisiz" in caplog.text and "999" in caplog.text
    with pytest.raises(ApplicationHandlerStop):
        asyncio.run(guard(SimpleNamespace(effective_chat=None), None))


# --- veritabanı ve depo ile ------------------------------------------------------------


@pytest.fixture
def services():
    settings = get_settings()
    store = BarStore(settings.data_dir)
    for symbol, step in [("THYAO", 0.5), ("ASELS", 0.3), ("GARAN", -0.1)]:
        store.write(Market.BIST, symbol, make_bars(date(2025, 1, 1), date(2025, 12, 31), 200, step))
    store.write(Market.INDEX, "XU100", make_bars(date(2025, 1, 1), date(2025, 12, 31), 100, 0.1))
    open_session = open_db(settings.data_dir / "portfoy.sqlite")
    with open_session() as db:
        portfolio = create_portfolio(
            db, "trend", "trend", 100_000, RiskConfig(max_positions=2), 0.0015, 0.001
        )
        run_portfolio(db, portfolio, store, date(2025, 12, 1))
        run_portfolio(db, portfolio, store, date(2025, 12, 31))
    return tg.BotServices(open_db=open_session, store=store, settings=settings)


def test_komutlar(services):
    commands = tg.Commands(services)

    [text] = commands.portfoy([])
    assert "<b>trend</b>" in text and "<pre>" in text and "THYAO" in text
    assert "adında portföy yok" in commands.portfoy(["yok"])[0]

    [text] = commands.sinyaller([])
    assert "<b>trend</b>" in text

    [text] = commands.hisse(["thyao"])
    assert "<b>THYAO</b>" in text and "SMA200" in text and "RSI(14)" in text
    assert "Trend takibi (trend): ✅" in text
    assert "Portföylerde" in text
    assert "Kullanım" in commands.hisse([])[0]
    assert "Geçersiz" in commands.hisse(["../../etc"])[0]
    assert "kayıtlı veri yok" in commands.hisse(["YOKK"])[0]

    [text] = commands.performans([])
    assert "XU100 aynı dönemde" in text and "En büyük düşüş" in text
    gap_line = next(line for line in text.splitlines() if line.startswith("Fark: "))
    assert gap_line.endswith(" puan") and "%" not in gap_line

    assert "/hisse" in commands.yardim([])[0]


@pytest.fixture
def us_services(services):
    """`services` + ABD hisseleri, SPY ve bir ABD portföyü."""
    store = services.store
    start, end = date(2025, 1, 1), date(2025, 12, 31)
    for symbol, step in [("AAPL", 0.4), ("BRK-B", 0.2)]:
        store.write(Market.US, symbol, make_bars(start, end, 150, step, clock.NYSE))
    store.write(Market.INDEX, "SPY", make_bars(start, end, 500, 0.3, clock.NYSE))
    with services.open_db() as db:
        portfolio = create_portfolio(
            db,
            "abd",
            "trend",
            10_000,
            RiskConfig(max_positions=2),
            0.001,
            0.0005,
            market=Market.US,
        )
        run_portfolio(db, portfolio, store, date(2025, 12, 1))
        run_portfolio(db, portfolio, store, date(2025, 12, 31))
    return services


def test_abd_komutlari(us_services):
    commands = tg.Commands(us_services)
    [text] = commands.hisse(["brk-b"])
    assert "<b>BRK-B</b> · ABD (NYSE/NASDAQ)" in text and "USD" in text
    assert "Portföylerde" in text and "abd:" in text
    [text] = commands.hisse(["THYAO"])
    assert "Borsa İstanbul" in text and "abd:" not in text  # ABD portföyü BIST hissesi tutmaz

    abd, trend = commands.performans([])
    assert "<b>abd</b> · ABD" in abd and "SPY aynı dönemde" in abd and "USD" in abd
    assert "XU100 aynı dönemde" in trend
    texts = commands.portfoy([])
    assert any("10." in s and "USD" in s for s in texts)


def test_abd_gunluk_isi_sessiz_ve_yalnizca_etkinse(services, monkeypatch):
    monkeypatch.setattr(clock.TradingCalendar, "is_trading_day", lambda self, day: True)
    calls = []

    def cycle(market):
        calls.append(market)
        return [_report(date(2025, 12, 31), market=market)]

    services.cycle = cycle
    job = tg.make_daily_job(services, CHAT_ID, Market.US, silent=True)
    bot = FakeBot()
    asyncio.run(job(SimpleNamespace(bot=bot)))
    assert calls == [] and bot.sent == []  # ABD verisi ve portföyü yok

    services.store.write(
        Market.US, "AAPL", make_bars(date(2025, 12, 1), date(2025, 12, 31), 150, 1, clock.NYSE)
    )
    asyncio.run(job(SimpleNamespace(bot=bot)))
    assert calls == [Market.US]
    assert "ABD" in bot.sent[0]["text"] and "USD" in bot.sent[0]["text"]
    assert all(m["disable_notification"] for m in bot.sent if "text" in m)


def test_abd_gunluk_isi_kendi_takvimine_bakar(services, monkeypatch):
    seen = []

    def is_trading_day(self, day):
        seen.append(self.code)
        return False

    monkeypatch.setattr(clock.TradingCalendar, "is_trading_day", is_trading_day)
    asyncio.run(tg.make_daily_job(services, CHAT_ID, Market.US)(SimpleNamespace(bot=FakeBot())))
    asyncio.run(tg.make_daily_job(services, CHAT_ID)(SimpleNamespace(bot=FakeBot())))
    assert seen == [clock.NYSE.code, clock.BIST.code]


def test_komut_isleyicisi_yanit_verir(services):
    commands = tg.Commands(services)
    handler = tg._command_handler(commands.hisse)
    update = _update(CHAT_ID, "/hisse THYAO")
    asyncio.run(handler(update, SimpleNamespace(args=["THYAO"])))
    assert "<b>THYAO</b>" in update.replies[0]

    def broken(args):
        raise RuntimeError("bozuk")

    update = _update(CHAT_ID)
    asyncio.run(tg._command_handler(broken)(update, SimpleNamespace(args=[])))
    assert "hata" in update.replies[0]


def _add_event(services, message="THYAO stop ile satıldı"):
    with services.open_db() as db:
        portfolio = get_portfolio(db, "trend")
        portfolio.events.append(Event(day=date(2025, 12, 31), kind="stop", message=message))
        db.commit()


def test_rapor_ve_uyarilar_gonderilir(services):
    _add_event(services)
    report = _report(date(2025, 12, 31))
    bot = FakeBot()
    with services.open_db() as db:
        sent = asyncio.run(tg.deliver(tg.TelegramSender(bot, CHAT_ID), db, [report]))
    assert sent == 2
    assert all(m["chat_id"] == CHAT_ID and m["parse_mode"] == "HTML" for m in bot.sent)
    assert "Uyarılar" in bot.sent[1]["text"] and "stop ile satıldı" in bot.sent[1]["text"]

    with services.open_db() as db:
        assert unnotified_events(db) == []
        # ikinci kez gönderilmez
        assert asyncio.run(tg.deliver(tg.TelegramSender(FakeBot(), CHAT_ID), db, [])) == 0


def test_gonderilemeyen_uyari_sonra_yeniden_denenir(services):
    from telegram.error import NetworkError

    _add_event(services)
    with services.open_db() as db, pytest.raises(NetworkError):
        asyncio.run(tg.deliver(tg.TelegramSender(FakeBot(fail=True), CHAT_ID), db, []))
    with services.open_db() as db:
        assert len(unnotified_events(db)) == 1


def test_gunluk_is(services, monkeypatch):
    calls = []

    def cycle(market):
        calls.append(market)
        return [_report(date(2025, 12, 31))]

    services.cycle = cycle
    job = tg.make_daily_job(services, CHAT_ID)
    bot = FakeBot()
    context = SimpleNamespace(bot=bot)

    monkeypatch.setattr(clock.TradingCalendar, "is_trading_day", lambda self, day: False)
    asyncio.run(job(context))
    assert calls == [] and bot.sent == []

    monkeypatch.setattr(clock.TradingCalendar, "is_trading_day", lambda self, day: True)
    asyncio.run(job(context))
    assert calls == [Market.BIST] and "📊" in bot.sent[0]["text"]
    assert bot.sent[0]["disable_notification"] is False

    services.cycle = lambda market: []
    bot.sent.clear()
    asyncio.run(job(context))
    assert "yeni gün yok" in bot.sent[0]["text"]

    def broken(market):
        raise RuntimeError("veri kaynağı çöktü")

    services.cycle = broken
    bot.sent.clear()
    asyncio.run(job(context))
    assert "başarısız" in bot.sent[0]["text"] and "çöktü" in bot.sent[0]["text"]


def test_uygulama_kurulur(services):
    application = tg.build_application("123:ABC", CHAT_ID, services, at=time(18, 45))
    names = {job.name for job in application.job_queue.jobs()}
    assert names == {"gunluk-dongu", "kalp-atisi"}
    assert len(application.handlers[-1]) == 1  # yetki kontrolü en önde
    jobs = tg.build_application("123:ABC", CHAT_ID, services).job_queue.jobs()
    assert [job.name for job in jobs] == ["kalp-atisi"]
    application = tg.build_application(
        "123:ABC", CHAT_ID, services, at=time(18, 45), us_at=time(17, 30)
    )
    names = {job.name for job in application.job_queue.jobs()}
    assert names == {"gunluk-dongu", "gunluk-dongu-abd", "kalp-atisi"}
    assert tg.schedule_text(time(18, 45), time(17, 30)) == (
        "Günlük döngü: BIST hafta içi 18:45 (İstanbul); ABD hafta içi 17:30 (New York, veri varsa)."
    )
    assert tg.schedule_text(None, None) == "Günlük döngü kapalı."


def test_menudeki_her_komut_calisir(services):
    from telegram.ext import CommandHandler

    application = tg.build_application("123:ABC", CHAT_ID, services)
    handled = set()
    for handler in application.handlers[0]:
        if isinstance(handler, CommandHandler):
            handled |= handler.commands
    assert {name for name, _ in tg.COMMANDS} <= handled


def test_gunluk_is_yedek_alir(services, monkeypatch):
    from borsa_asistani.ops.backup import list_backups

    monkeypatch.setattr(clock.TradingCalendar, "is_trading_day", lambda self, day: True)
    services.cycle = lambda market: [_report(date(2025, 12, 31))]
    bot = FakeBot()
    asyncio.run(tg.make_daily_job(services, CHAT_ID)(SimpleNamespace(bot=bot)))
    assert len(list_backups(services.settings.data_dir)) == 1
    assert not any("document" in m for m in bot.sent)  # varsayılan: Telegram'a gönderilmez

    services.settings = services.settings.model_copy(update={"backup_telegram": True})
    bot = FakeBot()
    asyncio.run(tg.make_daily_job(services, CHAT_ID)(SimpleNamespace(bot=bot)))
    [document] = [m for m in bot.sent if "document" in m]
    assert document["filename"].startswith("borsa-") and document["document"][:2] == b"PK"
    assert document["disable_notification"] is True and "Yedek" in document["caption"]


def test_hata_uyarilari_telegrama_gider():
    import logging

    log = logging.getLogger("borsa_asistani.deneme")
    bot = FakeBot()
    now = [0.0]

    async def main():
        handler = tg.TelegramAlertHandler(
            tg.TelegramSender(bot, CHAT_ID),
            asyncio.get_running_loop(),
            min_interval=600,
            clock=lambda: now[0],
        )
        root = logging.getLogger("borsa_asistani")
        root.addHandler(handler)
        try:
            try:
                raise ValueError("<kötü> veri")
            except ValueError:
                log.exception("Veri okunamadı")
            log.warning("yalnızca uyarı")  # ERROR altı: gönderilmez
            log.error("zaten bildirildi", extra={"alert": False})
            await asyncio.sleep(0.01)
            log.error("ikinci hata")  # 10 dakika dolmadı: bastırılır
            log.error("üçüncü hata")
            now[0] = 601
            log.error("dördüncü hata")
            await asyncio.sleep(0.01)
        finally:
            root.removeHandler(handler)

    asyncio.run(main())
    assert len(bot.sent) == 2
    first, second = (m["text"] for m in bot.sent)
    assert "Veri okunamadı" in first and "ValueError: &lt;kötü&gt; veri" in first
    assert "dördüncü hata" in second and "2 hata daha" in second


def test_baglanti_hatasi_uyari_degil(caplog):
    from telegram.error import NetworkError

    context = SimpleNamespace(error=NetworkError("bağlantı koptu"))
    with caplog.at_level("WARNING", logger="borsa_asistani"):
        asyncio.run(tg._on_error(None, context))
    [record] = caplog.records
    assert record.levelname == "WARNING"
    context = SimpleNamespace(error=RuntimeError("bozuk"))
    caplog.clear()
    with caplog.at_level("WARNING", logger="borsa_asistani"):
        asyncio.run(tg._on_error(None, context))
    assert caplog.records[0].levelname == "ERROR"


def test_isletim_mesajlari():
    text = messages.error_alert("x" * 2000, "Hata: <b>", suppressed=3)
    assert len(text) < 1500 and "&lt;b&gt;" in text and "3 hata daha" in text
    assert "sürüm 1.0 (abc)" in messages.startup_text("1.0 (abc)", "Günlük döngü kapalı.")
    assert messages.backup_caption("borsa-1.zip", 20480) == "💾 Yedek: borsa-1.zip (20 KB)"
