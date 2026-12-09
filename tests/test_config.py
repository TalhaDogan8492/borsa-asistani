from decimal import Decimal

import pytest
from pydantic import ValidationError

from borsa_asistani.core.config import Settings, get_settings


def test_varsayilanlar(tmp_path):
    settings = get_settings()
    assert settings.data_dir == tmp_path / "veri"
    assert settings.log_dir == tmp_path / "veri" / "logs"
    assert settings.log_level == "INFO"
    assert settings.initial_cash == Decimal("100000")
    assert settings.telegram_bot_token is None


def test_ortam_degiskeni_okunur(monkeypatch):
    monkeypatch.setenv("BORSA_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("BORSA_INITIAL_CASH", "5000")
    settings = Settings()
    assert settings.log_level == "DEBUG"
    assert settings.initial_cash == Decimal("5000")


def test_env_dosyasi_okunur(tmp_path):
    (tmp_path / ".env").write_text("BORSA_TELEGRAM_CHAT_ID=12345\n", encoding="utf-8")
    assert Settings().telegram_chat_id == "12345"


def test_gizli_bilgi_maskelenir(monkeypatch):
    monkeypatch.setenv("BORSA_TELEGRAM_BOT_TOKEN", "cok-gizli")
    settings = Settings()
    assert "cok-gizli" not in repr(settings)
    assert settings.telegram_bot_token.get_secret_value() == "cok-gizli"


@pytest.mark.parametrize(
    ("key", "value"), [("BORSA_LOG_LEVEL", "YANLIS"), ("BORSA_INITIAL_CASH", "0")]
)
def test_gecersiz_deger_reddedilir(monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(ValidationError):
        Settings()


def test_ayarlar_onbellekte_tutulur():
    assert get_settings() is get_settings()
