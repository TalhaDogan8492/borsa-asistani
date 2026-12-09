from datetime import date

import pandas as pd
import pytest

from borsa_asistani.core.clock import BIST_TZ
from borsa_asistani.data.base import DataSourceError
from borsa_asistani.data.bist import BistSource
from borsa_asistani.data.models import Market

# 2026-01-05 Pazartesi ... 2026-01-09 Cuma
DAYS = pd.date_range("2026-01-05 09:00", periods=5, freq="D", tz=BIST_TZ)


def borsapy_frame(index=DAYS):
    n = len(index)
    return pd.DataFrame(
        {
            "Open": [10.0] * n,
            "High": [11.0] * n,
            "Low": [9.0] * n,
            "Close": [10.5] * n,
            "Volume": [1000.0] * n,
        },
        index=pd.DatetimeIndex(index, name="Date"),
    )


class FakeTicker:
    def __init__(self, client, symbol):
        self.client, self.symbol = client, symbol

    def history(self, **kwargs):
        self.client.history_calls.append((self.symbol, kwargs))
        if self.symbol == "HATA":
            raise RuntimeError("bağlantı koptu")
        return self.client.frame


class FakeIndex:
    def __init__(self, client, name):
        self.components = client.components


class FakeBorsapy:
    def __init__(self, frame=None, components=None):
        self.frame = borsapy_frame() if frame is None else frame
        self.components = components or [{"symbol": "THYAO", "name": "TÜRK HAVA YOLLARI"}]
        self.history_calls = []

    def Ticker(self, symbol):
        return FakeTicker(self, symbol)

    def Index(self, name):
        return FakeIndex(self, name)


def source(client, moment):
    return BistSource(client=client, min_interval=0, now=lambda: moment)


AFTER_CLOSE = pd.Timestamp("2026-01-09 19:00", tz=BIST_TZ).to_pydatetime()
DURING_SESSION = pd.Timestamp("2026-01-09 14:00", tz=BIST_TZ).to_pydatetime()


def test_standart_bicime_cevirir():
    bars = source(FakeBorsapy(), AFTER_CLOSE).fetch_bars("THYAO")
    assert list(bars["date"].dt.date) == [date(2026, 1, d) for d in range(5, 10)]
    assert bars["close"].iloc[0] == 10.5


def test_seans_icindeki_yarim_mum_atilir():
    bars = source(FakeBorsapy(), DURING_SESSION).fetch_bars("THYAO")
    assert bars["date"].iloc[-1].date() == date(2026, 1, 8)


def test_baslangic_tarihi_iletilir_ve_uygulanir():
    client = FakeBorsapy()
    bars = source(client, AFTER_CLOSE).fetch_bars("THYAO", start=date(2026, 1, 7))
    assert client.history_calls[-1][1]["start"] == "2026-01-07"
    assert bars["date"].iloc[0].date() == date(2026, 1, 7)


def test_baslangic_yoksa_tum_gecmis_istenir():
    client = FakeBorsapy()
    source(client, AFTER_CLOSE).fetch_bars("THYAO")
    assert client.history_calls[-1][1]["period"] == "max"


def test_bos_yanit_bos_tablo():
    client = FakeBorsapy(frame=pd.DataFrame())
    assert source(client, AFTER_CLOSE).fetch_bars("THYAO").empty


def test_kaynak_hatasi_sarilir():
    with pytest.raises(DataSourceError, match="HATA"):
        source(FakeBorsapy(), AFTER_CLOSE).fetch_bars("HATA")


def test_endeks_bilesenleri():
    instruments = source(FakeBorsapy(), AFTER_CLOSE).list_instruments()
    assert instruments[0].symbol == "THYAO"
    assert instruments[0].market is Market.BIST


def test_bos_bilesen_listesi_hata():
    client = FakeBorsapy()
    client.components = []
    with pytest.raises(DataSourceError):
        source(client, AFTER_CLOSE).list_instruments()
