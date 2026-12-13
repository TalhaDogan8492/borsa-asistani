from datetime import date, datetime

import pytest
from helpers import FakeSource, make_bars
from typer.testing import CliRunner

from borsa_asistani import __version__, cli
from borsa_asistani.cli import app
from borsa_asistani.core.config import get_settings
from borsa_asistani.data.models import Market
from borsa_asistani.storage.bars import BarStore

runner = CliRunner()


def test_yardim():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "status" in result.output
    assert "config" in result.output


def test_surum():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_status():
    result = runner.invoke(app, ["status"])
    assert result.exit_code == 0
    assert "Seans" in result.output


def test_config_gizli_bilgiyi_gostermez(monkeypatch):
    monkeypatch.setenv("BORSA_TELEGRAM_BOT_TOKEN", "cok-gizli")
    result = runner.invoke(app, ["config"])
    assert result.exit_code == 0
    assert "cok-gizli" not in result.output
    assert "**********" in result.output


def test_data_akisi(monkeypatch):
    from datetime import date

    from helpers import FakeSource, make_bars

    from borsa_asistani import cli

    src = FakeSource({"THYAO": make_bars(date(2026, 1, 5), date(2026, 1, 30))})
    monkeypatch.setattr(cli, "_source", lambda market=None, **_: src)

    result = runner.invoke(app, ["data", "update"])
    assert result.exit_code == 0, result.output
    assert "1 başarılı, 0 hatalı" in result.output

    result = runner.invoke(app, ["data", "status"])
    assert "THYAO" in result.output

    result = runner.invoke(app, ["data", "show", "thyao", "-n", "3"])
    assert result.exit_code == 0
    assert "2026-01-30" in result.output

    result = runner.invoke(app, ["data", "check"])
    assert result.exit_code == 0
    assert "0 hata" in result.output


def test_data_update_hepsi_hataliysa_cikis_kodu(monkeypatch):
    from helpers import FakeSource

    from borsa_asistani import cli

    monkeypatch.setattr(cli, "_source", lambda market=None, **_: FakeSource())
    result = runner.invoke(app, ["data", "update", "YOK"])
    assert result.exit_code == 1


def test_data_bos_depo():
    assert "BIST deposu boş" in runner.invoke(app, ["data", "status"]).output
    assert runner.invoke(app, ["data", "show", "THYAO"]).exit_code == 1


def test_strategies_ve_backtest(monkeypatch, tmp_path):
    from datetime import date

    from helpers import make_bars

    from borsa_asistani.core.config import get_settings
    from borsa_asistani.data.models import Market
    from borsa_asistani.storage.bars import BarStore

    store = BarStore(get_settings().data_dir)
    for symbol, step in [("THYAO", 0.5), ("ASELS", -0.2)]:
        store.write(Market.BIST, symbol, make_bars(date(2024, 1, 1), date(2025, 12, 31), 200, step))
    store.write(Market.INDEX, "XU100", make_bars(date(2024, 1, 1), date(2025, 12, 31), 100, 0.1))

    result = runner.invoke(app, ["strategies"])
    assert "trend" in result.output and "donus" in result.output

    report = tmp_path / "rapor.html"
    result = runner.invoke(
        app, ["backtest", "trend", "--start", "2025-01-01", "--report", str(report)]
    )
    assert result.exit_code == 0, result.output
    assert "XU100" in result.output
    assert report.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")

    assert runner.invoke(app, ["backtest", "yok"]).exit_code == 2
    assert runner.invoke(app, ["backtest", "trend", "YOKHISSE", "--no-report"]).exit_code == 1


def test_portfoy_komutlari():
    from datetime import date

    from helpers import make_bars

    from borsa_asistani.core.config import get_settings
    from borsa_asistani.data.models import Market
    from borsa_asistani.storage.bars import BarStore

    store = BarStore(get_settings().data_dir)
    for symbol, step in [("THYAO", 0.5), ("ASELS", 0.3)]:
        store.write(Market.BIST, symbol, make_bars(date(2025, 1, 1), date(2025, 12, 31), 200, step))

    result = runner.invoke(app, ["portfolio", "create", "deneme", "--strategy", "trend"])
    assert result.exit_code == 0, result.output
    assert (
        runner.invoke(app, ["portfolio", "create", "deneme", "--strategy", "trend"]).exit_code == 2
    )

    result = runner.invoke(app, ["run", "--no-update"])
    assert result.exit_code == 0, result.output
    assert "yarın: alış" in result.output

    result = runner.invoke(app, ["portfolio", "list"])
    assert "deneme" in result.output
    result = runner.invoke(app, ["portfolio", "show", "deneme"])
    assert "Bekleyen emirler" in result.output and "alış" in result.output

    assert runner.invoke(app, ["portfolio", "show", "yok"]).exit_code == 1
    assert runner.invoke(app, ["portfolio", "delete", "deneme", "--yes"]).exit_code == 0
    assert "Henüz portföy yok" in runner.invoke(app, ["portfolio", "list"]).output


def test_sektor_indirme(monkeypatch):
    from datetime import date

    from helpers import make_bars

    from borsa_asistani import cli
    from borsa_asistani.core.config import get_settings
    from borsa_asistani.data.base import DataSourceError
    from borsa_asistani.data.models import Market
    from borsa_asistani.storage.bars import BarStore
    from borsa_asistani.storage.instruments import load_sectors

    store = BarStore(get_settings().data_dir)
    for symbol in ["THYAO", "GARAN", "XXXXX"]:
        store.write(Market.BIST, symbol, make_bars(date(2025, 1, 1), date(2025, 1, 31)))

    class Source:
        def fetch_sector(self, symbol):
            if symbol == "XXXXX":
                raise DataSourceError("bulunamadı")
            return {"THYAO": "Ulaştırma", "GARAN": "Banka"}[symbol]

    monkeypatch.setattr(cli, "_source", lambda market=None, **_: Source())
    result = runner.invoke(app, ["data", "sectors"])
    assert result.exit_code == 0, result.output
    assert "hatalı: XXXXX" in result.output
    assert load_sectors(get_settings().data_dir) == {"THYAO": "Ulaştırma", "GARAN": "Banka"}


# --- Telegram ----------------------------------------------------------------------


CHAT_ID = 4242


@pytest.fixture
def fake_bot(monkeypatch):
    from helpers import FakeBot

    from borsa_asistani.notify import telegram as tg

    bot = FakeBot()

    class FakeBotFactory:
        def __init__(self, token):
            self.token = token

        async def __aenter__(self):
            return bot

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(tg, "Bot", FakeBotFactory)
    return bot


def test_cli_notify_test(monkeypatch, fake_bot):
    result = runner.invoke(app, ["notify", "test"])
    assert result.exit_code == 2 and "ayarlı değil" in result.output

    monkeypatch.setenv("BORSA_TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.setenv("BORSA_TELEGRAM_CHAT_ID", str(CHAT_ID))
    get_settings.cache_clear()
    result = runner.invoke(app, ["notify", "test"])
    assert result.exit_code == 0, result.output
    assert "bağlantı testi" in fake_bot.sent[0]["text"]

    fake_bot.fail = True
    assert runner.invoke(app, ["notify", "test"]).exit_code == 1

    monkeypatch.setenv("BORSA_TELEGRAM_CHAT_ID", "abc")
    get_settings.cache_clear()
    assert runner.invoke(app, ["bot"]).exit_code == 2


def test_cli_run_raporu_gonderir(monkeypatch, fake_bot):
    store = BarStore(get_settings().data_dir)
    store.write(Market.BIST, "THYAO", make_bars(date(2025, 1, 1), date(2025, 12, 31), 200, 0.5))
    assert (
        runner.invoke(app, ["portfolio", "create", "deneme", "--strategy", "trend"]).exit_code == 0
    )

    result = runner.invoke(app, ["run", "--no-update"])
    assert result.exit_code == 0, result.output
    assert fake_bot.sent == []  # Telegram ayarlı değil

    monkeypatch.setenv("BORSA_TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.setenv("BORSA_TELEGRAM_CHAT_ID", str(CHAT_ID))
    get_settings.cache_clear()
    result = runner.invoke(app, ["run", "--no-update", "--no-notify"])
    assert fake_bot.sent == []

    def fresh_run():
        runner.invoke(app, ["portfolio", "delete", "deneme", "--yes"])
        runner.invoke(app, ["portfolio", "create", "deneme", "--strategy", "trend"])
        return runner.invoke(app, ["run", "--no-update"])

    result = fresh_run()
    assert result.exit_code == 0, result.output
    assert "Telegram'a 1 mesaj gönderildi" in result.output
    assert "<b>deneme</b>" in fake_bot.sent[0]["text"]

    fake_bot.fail = True
    result = fresh_run()
    assert result.exit_code == 0
    assert "gönderilemedi" in result.output


def test_kaynak_coktugunde_hata_loglanir(monkeypatch):
    import logging

    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = records.append
    logger = logging.getLogger("borsa_asistani")
    source = FakeSource({"THYAO": make_bars(date(2025, 1, 1), date(2025, 1, 31))})
    source.fail = {"THYAO", "XU100"}
    monkeypatch.setattr(cli, "_source", lambda market=None, **_: source)
    logger.addHandler(handler)
    try:
        cli.run_cycle()
    finally:
        logger.removeHandler(handler)
    [error] = [r for r in records if r.levelno == logging.ERROR]
    assert "hiçbiri indirilemedi" in error.getMessage()


def test_gunluk_yedek_ve_uyari(monkeypatch, fake_bot, capsys):
    from borsa_asistani.ops.backup import list_backups

    monkeypatch.setenv("BORSA_TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.setenv("BORSA_TELEGRAM_CHAT_ID", str(CHAT_ID))
    get_settings.cache_clear()
    cli.daily_backup()  # yedeklenecek veri yok: uyarı gider
    assert "Yedek alınamadı" in capsys.readouterr().err
    assert "❗" in fake_bot.sent[-1]["text"]

    runner.invoke(app, ["portfolio", "create", "deneme", "--strategy", "trend"])
    fake_bot.sent.clear()
    cli.daily_backup()
    assert len(list_backups(get_settings().data_dir)) == 1 and fake_bot.sent == []

    monkeypatch.setenv("BORSA_BACKUP_TELEGRAM", "true")
    get_settings.cache_clear()
    cli.daily_backup()
    assert fake_bot.sent[-1]["filename"].startswith("borsa-")


def test_abd_veri_guncelleme(monkeypatch):
    from borsa_asistani.data.models import Instrument
    from borsa_asistani.storage.instruments import load_sectors

    class UsFake(FakeSource):
        market = Market.US

        def list_instruments(self):
            return [Instrument(s, s, Market.US, "USD", "Energy") for s in sorted(self.data)]

        def fetch_sector(self, symbol):
            return "Energy"

    data = {"XOM": make_bars(date(2026, 1, 5), date(2026, 1, 30))}
    seen = []

    def fake_source(market=None, benchmark=False):
        seen.append((market, benchmark))
        src = UsFake({**data, "SPY": data["XOM"]})
        src.market = Market.INDEX if benchmark else market
        return src

    monkeypatch.setattr(cli, "_source", fake_source)
    result = runner.invoke(app, ["data", "update", "--market", "abd"])
    assert result.exit_code == 0, result.output
    assert "ABD (NYSE/NASDAQ)" in result.output
    assert seen == [(Market.US, False), (Market.US, True)]
    store = BarStore(get_settings().data_dir)
    assert store.symbols(Market.US) == ["SPY", "XOM"]  # sahte liste SPY'ı da içeriyor
    assert store.symbols(Market.INDEX) == ["SPY"]
    assert load_sectors(get_settings().data_dir, Market.US)["XOM"] == "Energy"

    assert "XOM" in runner.invoke(app, ["data", "status", "-m", "ABD"]).output
    assert runner.invoke(app, ["data", "show", "XOM", "-m", "ABD"]).exit_code == 0
    assert runner.invoke(app, ["data", "show", "XOM"]).exit_code == 1  # BIST'te yok
    assert runner.invoke(app, ["data", "check", "-m", "ABD"]).exit_code == 0


def test_bilinmeyen_piyasa_secenegi():
    result = runner.invoke(app, ["data", "status", "--market", "LSE"])
    assert result.exit_code == 2
    assert "Bilinmeyen piyasa" in result.output


def test_abd_backtest_ve_portfoy(monkeypatch, tmp_path):
    from borsa_asistani.core import clock

    def us_bars(first, step):
        return make_bars(date(2024, 1, 2), date(2025, 12, 31), first, step, calendar=clock.NYSE)

    store = BarStore(get_settings().data_dir)
    for symbol, step in [("AAPL", 0.5), ("XOM", 0.3)]:
        store.write(Market.US, symbol, us_bars(200, step))
    store.write(Market.INDEX, "SPY", us_bars(400, 0.2))

    report = tmp_path / "abd.html"
    result = runner.invoke(
        app, ["backtest", "trend", "-m", "ABD", "--start", "2025-01-02", "--report", str(report)]
    )
    assert result.exit_code == 0, result.output
    assert "SPY" in result.output and "USD" in result.output
    html = report.read_text(encoding="utf-8")
    assert "ABD (NYSE/NASDAQ)" in html and "Kâr/zarar (USD)" in html and "XU100" not in html

    result = runner.invoke(app, ["portfolio", "create", "abd", "--strategy", "trend", "-m", "ABD"])
    assert result.exit_code == 0, result.output
    assert "100.000 USD" in result.output

    # ABD verisi var: BIST'e dokunmadan yalnızca ABD işlenir
    monkeypatch.setattr(clock.NYSE, "now", lambda: datetime(2026, 1, 5, 18, tzinfo=clock.NYSE_TZ))
    result = runner.invoke(app, ["run", "--no-update", "-m", "ABD"])
    assert result.exit_code == 0, result.output
    assert "[abd] 2025-12-31" in result.output and "USD" in result.output

    result = runner.invoke(app, ["portfolio", "list"])
    assert "ABD" in result.output and "USD" in result.output
    result = runner.invoke(app, ["portfolio", "show", "abd"])
    assert "ABD (NYSE/NASDAQ)" in result.output


def test_etkin_piyasalar(monkeypatch):
    store = BarStore(get_settings().data_dir)
    with cli._db() as db:
        assert cli.active_markets(store, db) == [Market.BIST]
        store.write(Market.US, "AAPL", make_bars(date(2025, 1, 2), date(2025, 1, 31)))
        assert cli.active_markets(store, db) == [Market.BIST, Market.US]


def test_status_iki_piyasayi_gosterir():
    result = runner.invoke(app, ["status"])
    assert "Borsa İstanbul" in result.output and "ABD (NYSE/NASDAQ)" in result.output
    assert "America/New_York" in result.output


def test_zamanlayici_isleri_piyasa_basina(monkeypatch):
    from borsa_asistani.core import clock

    calls = []
    monkeypatch.setattr(clock.TradingCalendar, "is_trading_day", lambda self, day: True)
    monkeypatch.setattr(cli, "run_cycle", lambda market=None, **_: calls.append(market) or [])
    monkeypatch.setattr(cli, "notify_reports", lambda reports, silent=False: calls.append(silent))
    monkeypatch.setattr(cli, "daily_backup", lambda: calls.append("yedek"))

    cli.scheduled_job(Market.US)()
    assert calls == []  # ABD verisi veya portföyü yok: atlanır
    cli.scheduled_job(Market.BIST)()
    assert calls == [Market.BIST, False, "yedek"]

    calls.clear()
    BarStore(get_settings().data_dir).write(
        Market.US, "AAPL", make_bars(date(2025, 1, 2), date(2025, 1, 31), calendar=clock.NYSE)
    )
    cli.scheduled_job(Market.US)()
    assert calls == [Market.US, True, "yedek"]  # gece gelen ABD raporu sessiz
