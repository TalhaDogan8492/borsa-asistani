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
