from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from borsa_asistani.core.clock import NYSE_TZ
from borsa_asistani.data.base import DataSourceError
from borsa_asistani.data.models import Market
from borsa_asistani.data.us import UsSource, parse_sp500

# 2026-12-07 Pazartesi ... 2026-12-11 Cuma (Yahoo günlük mumları New York gece yarısında)
DAYS = pd.date_range("2026-12-07", periods=5, freq="D", tz=NYSE_TZ)
#: Cuma kapanışından sonra, kesinleşmiş
AFTER_CLOSE = datetime(2026, 12, 11, 18, 0, tzinfo=NYSE_TZ)
#: Cuma seansı sürerken
DURING = datetime(2026, 12, 11, 12, 0, tzinfo=NYSE_TZ)


def yahoo_frame(index=DAYS):
    n = len(index)
    return pd.DataFrame(
        {
            "Open": [100.0] * n,
            "High": [102.0] * n,
            "Low": [99.0] * n,
            "Close": [101.0] * n,
            "Adj Close": [100.5] * n,
            "Volume": [5_000_000] * n,
        },
        index=pd.DatetimeIndex(index, name="Date"),
    )


class FakeYahoo:
    def __init__(self, frame=None):
        self.frame = yahoo_frame() if frame is None else frame
        self.calls = []

    def Ticker(self, symbol):
        client = self

        class Ticker:
            def history(self, **kwargs):
                client.calls.append((symbol, kwargs))
                if symbol == "HATA":
                    raise RuntimeError("Too Many Requests")
                return client.frame

        return Ticker()


def row(symbol, name, sector):
    return f"<tr><td><a href='#'>{symbol}</a></td><td>{name}</td><td>{sector}</td><td>x</td></tr>"


def sp500_page(count=450):
    rows = [row("MMM", "3M", "Industrials"), row("BRK.B", "Berkshire Hathaway", "Financials")]
    rows += [row(f"S{i}", f"Şirket {i}", "Energy") for i in range(count - 2)]
    return (
        "<html><body><table id='diger'><tr><td>yanlış tablo</td></tr></table>"
        "<table class='wikitable' id='constituents'><tbody>"
        "<tr><th><a>Symbol</a></th><th>Security</th><th><a>GICS</a> Sector</th><th>X</th></tr>"
        + "".join(rows)
        + "</tbody></table></body></html>"
    )


def source(client=None, moment=AFTER_CLOSE, page=None):
    return UsSource(
        client=client or FakeYahoo(),
        min_interval=0,
        now=lambda: moment,
        fetch_page=lambda url: page if page is not None else sp500_page(),
    )


def test_sp500_listesi_okunur():
    instruments = parse_sp500(sp500_page())
    assert len(instruments) == 450
    mmm, brk = instruments[0], instruments[1]
    assert (mmm.symbol, mmm.name, mmm.sector) == ("MMM", "3M", "Industrials")
    assert brk.symbol == "BRK-B"  # Yahoo biçimi
    assert brk.market is Market.US
    assert brk.currency == "USD"


def test_eksik_veya_bozuk_liste_reddedilir():
    with pytest.raises(DataSourceError, match="eksik"):
        parse_sp500(sp500_page(count=10))
    with pytest.raises(DataSourceError, match="bulunamadı"):
        parse_sp500("<html><table id='baska'></table></html>")


def test_liste_ve_sektor_kaynaktan():
    src = source()
    assert len(src.list_instruments()) == 450
    assert src.fetch_sector("MMM") == "Industrials"
    assert src.fetch_sector("YOK") is None


def test_liste_alinamazsa_kaynak_hatasi():
    def fail(url):
        raise OSError("ağ yok")

    src = UsSource(client=FakeYahoo(), min_interval=0, fetch_page=fail)
    with pytest.raises(DataSourceError, match="S&P 500"):
        src.list_instruments()


def test_fiyatlar_standart_bicimde_ve_bolunme_duzeltmeli():
    client = FakeYahoo()
    bars = source(client).fetch_bars("AAPL")
    assert list(bars.columns) == ["date", "open", "high", "low", "close", "volume"]
    assert bars["date"].iloc[0] == pd.Timestamp("2026-12-07")
    assert bars["close"].iloc[-1] == 101.0  # temettü düzeltmeli "Adj Close" kullanılmaz
    symbol, kwargs = client.calls[0]
    assert symbol == "AAPL"
    assert kwargs["auto_adjust"] is False
    assert kwargs["start"] == "2000-01-01"


def test_kesinlesmemis_gun_atilir():
    bars = source(moment=DURING).fetch_bars("AAPL")
    assert bars["date"].iloc[-1] == pd.Timestamp("2026-12-10")


def test_bos_satirlar_atilir():
    frame = yahoo_frame()
    frame.iloc[1, frame.columns.get_loc("Close")] = np.nan
    frame.iloc[2, frame.columns.get_loc("Volume")] = np.nan
    bars = source(FakeYahoo(frame)).fetch_bars("AAPL")
    assert len(bars) == 4
    assert (bars["volume"] >= 0).all()


def test_baslangic_gunu_verilirse():
    client = FakeYahoo()
    bars = source(client).fetch_bars("AAPL", start=date(2026, 12, 9))
    assert client.calls[0][1]["start"] == "2026-12-09"
    assert bars["date"].iloc[0] == pd.Timestamp("2026-12-09")


def test_kaynak_hatasi_sarilir():
    with pytest.raises(DataSourceError, match="HATA"):
        source().fetch_bars("HATA")


def test_bos_yanit():
    assert source(FakeYahoo(yahoo_frame(DAYS[:0]))).fetch_bars("YOK").empty


def test_desteklenmeyen_evren():
    with pytest.raises(ValueError, match="SP500"):
        UsSource(universe="NDX")


def test_kucuk_aralik_hatasi_onarilir_buyugu_reddedilir(caplog):
    frame = yahoo_frame()
    frame.iloc[1, frame.columns.get_loc("Open")] = 98.9  # en düşük 99,0'ın %0,1 altında
    bars = source(FakeYahoo(frame)).fetch_bars("HUBB")
    assert bars["low"].iloc[1] == 98.9
    assert "aralık dışı" in caplog.text

    frame.iloc[1, frame.columns.get_loc("Open")] = 90.0  # %9 altında: bozuk veri
    with pytest.raises(ValueError, match="tutarsız"):
        source(FakeYahoo(frame)).fetch_bars("HUBB")


def test_endekse_giris_gunu_okunur():
    page = (
        sp500_page()
        .replace("<th>X</th></tr>", "<th>X</th><th>Date added</th></tr>")
        .replace("<td>x</td></tr>", "<td>x</td><td>2024-09-23</td></tr>", 1)
    )
    first, second = parse_sp500(page)[:2]
    assert first.added == date(2024, 9, 23)
    assert second.added is None
