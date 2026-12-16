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


class _Offline:
    """Testte ağa çıkmaya çalışan kod bu hatayı alır (kaynak erişilemiyor gibi)."""

    def __getattr__(self, name):
        raise ConnectionError("testte ağ kapalı")


@pytest.fixture(autouse=True)
def offline_sources(request, monkeypatch):
    """Etken, makro ve olay kaynakları testlerde ağa çıkmasın (`live` testleri hariç).

    Hisse kaynakları testlerde zaten sahtesiyle değiştiriliyor; bu üçü günlük döngü ve
    `/neden` içinde dolaylı çağrıldığı için burada topluca kapatılır. Bir test kendi
    sahtesini verebilir (ör. `FactorSource(client=...)`).
    """
    if request.node.get_closest_marker("live"):
        return

    from borsa_asistani.data import events, factors, macro

    def offline(*args, **kwargs):
        raise ConnectionError("testte ağ kapalı")

    monkeypatch.setattr(
        factors.FactorSource, "client", property(lambda self: self._client or _Offline())
    )
    for module in (macro, events):
        for market in list(module.FETCHERS):
            monkeypatch.setitem(module.FETCHERS, market, offline)
