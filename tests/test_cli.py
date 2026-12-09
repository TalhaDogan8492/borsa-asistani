from typer.testing import CliRunner

from borsa_asistani import __version__
from borsa_asistani.cli import app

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
    monkeypatch.setattr(cli, "_source", lambda: src)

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

    monkeypatch.setattr(cli, "_source", lambda: FakeSource())
    result = runner.invoke(app, ["data", "update", "YOK"])
    assert result.exit_code == 1


def test_data_bos_depo():
    assert "Depo boş" in runner.invoke(app, ["data", "status"]).output
    assert runner.invoke(app, ["data", "show", "THYAO"]).exit_code == 1
