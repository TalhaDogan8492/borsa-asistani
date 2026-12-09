import asyncio
from datetime import date, time
from types import SimpleNamespace

import pytest
from helpers import FakeBot, make_bars
from telegram.ext import ApplicationHandlerStop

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
    from borsa_asistani.core import clock

    calls = []

    def cycle():
        calls.append(1)
        return [_report(date(2025, 12, 31))]

    services.cycle = cycle
    job = tg.make_daily_job(services, CHAT_ID)
    bot = FakeBot()
    context = SimpleNamespace(bot=bot)

    monkeypatch.setattr(clock, "is_trading_day", lambda day: False)
    asyncio.run(job(context))
    assert calls == [] and bot.sent == []

    monkeypatch.setattr(clock, "is_trading_day", lambda day: True)
    asyncio.run(job(context))
    assert calls == [1] and "📊" in bot.sent[0]["text"]

    services.cycle = lambda: []
    bot.sent.clear()
    asyncio.run(job(context))
    assert "yeni gün yok" in bot.sent[0]["text"]

    def broken():
        raise RuntimeError("veri kaynağı çöktü")

    services.cycle = broken
    bot.sent.clear()
    asyncio.run(job(context))
    assert "başarısız" in bot.sent[0]["text"] and "çöktü" in bot.sent[0]["text"]


def test_uygulama_kurulur(services):
    application = tg.build_application("123:ABC", CHAT_ID, services, at=time(18, 45))
    [job] = application.job_queue.jobs()
    assert job.name == "gunluk-dongu"
    assert len(application.handlers[-1]) == 1  # yetki kontrolü en önde
    assert tg.build_application("123:ABC", CHAT_ID, services).job_queue.jobs() == ()
