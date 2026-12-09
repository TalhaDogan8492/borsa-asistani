import os

import pytest

from borsa_asistani.core.config import get_settings


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    """Testler gerçek `.env` dosyasından ve kullanıcının ayarlarından etkilenmesin."""
    monkeypatch.chdir(tmp_path)  # .env çalışma klasöründen okunur; boş klasöre geç
    for key in list(os.environ):
        if key.startswith("BORSA_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("BORSA_DATA_DIR", str(tmp_path / "veri"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
