"""Faz 8 veri kaynakları: etken serileri, makro veriler ve şirket olayları (ağsız)."""

from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from borsa_asistani.core.config import get_settings
from borsa_asistani.data import events as ev
from borsa_asistani.data.base import DataSourceError
from borsa_asistani.data.factors import FACTORS, MARKET_FACTORS, FactorSource, factor_keys
from borsa_asistani.data.macro import load_macro, parse_fred, tr_values, update_macro, us_values
from borsa_asistani.data.models import Market
from borsa_asistani.storage.bars import BarStore

# --- etken serileri ------------------------------------------------------------------------


class FakeTicker:
    def __init__(self, table):
        self.table = table
        self.calls = []

    def history(self, **kwargs):
        self.calls.append(kwargs)
        return self.table


class FakeYahoo:
    def __init__(self, tables):
        self.tickers = {k: FakeTicker(v) for k, v in tables.items()}

    def Ticker(self, code):
        return self.tickers[code]


def _fx_table():
    index = pd.DatetimeIndex(
        ["2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16"], tz="Europe/London"
    )
    return pd.DataFrame(
        {
            # Yahoo döviz verisinde en yüksek bazen kapanışın altında kalır
            "Open": [51.0, 51.2, 51.2, 51.3],
            "High": [51.3, 51.1, 51.3, 51.4],
            "Low": [50.9, 51.1, 51.2, 51.2],
            "Close": [51.2, 51.23, 51.25, 51.3],
            "Volume": [0, 0, 0, None],
        },
        index=index,
    )


def test_etken_kaynagi():
    yahoo = FakeYahoo({"TRY=X": _fx_table()})
    source = FactorSource(["USDTRY"], client=yahoo, min_interval=0)
    assert [i.symbol for i in source.list_instruments()] == ["USDTRY"]
    bars = source.fetch_bars("USDTRY")
    # günü bitmemiş mum da alınır (BIST kapanışındaki kur); hacmi boş olsa da
    assert bars["date"].dt.date.tolist() == [
        date(2026, 12, 11),
        date(2026, 12, 14),
        date(2026, 12, 15),
        date(2026, 12, 16),
    ]
    assert (bars["high"] >= bars[["open", "close"]].max(axis=1)).all()
    assert bars.loc[1, "high"] == pytest.approx(51.23)
    assert bars["volume"].tolist() == [0.0] * 4
    assert yahoo.tickers["TRY=X"].calls[0]["start"] == "2010-01-01"

    later = source.fetch_bars("USDTRY", start=date(2026, 12, 14))
    assert len(later) == 3
    with pytest.raises(DataSourceError):
        source.fetch_bars("YOK")
    with pytest.raises(ValueError, match="Bilinmeyen etken"):
        FactorSource(["YOK"])


def test_piyasa_etkenleri():
    assert factor_keys(Market.BIST) == list(MARKET_FACTORS[Market.BIST])
    everything = factor_keys()
    assert len(everything) == len(set(everything))
    assert set(everything) <= set(FACTORS)
    assert FACTORS["ABD10Y"].kind == "change"


def test_etken_guncellemesi_depoya_yazar(monkeypatch):
    from borsa_asistani import cli

    tables = {FACTORS[k].ticker: _fx_table() for k in factor_keys(Market.BIST)}
    monkeypatch.setattr(FactorSource, "client", property(lambda self: FakeYahoo(tables)))
    store = BarStore(get_settings().data_dir)
    results = cli._update_factors(Market.BIST, store)
    assert {r.symbol for r in results} == set(factor_keys(Market.BIST))
    assert store.symbols(Market.FACTOR) == sorted(factor_keys(Market.BIST))


def test_etken_kaynagi_erisilemezse_dongu_surer(monkeypatch):
    """Testte ağ kapalı (conftest): etkenler hata verir ama günlük döngü durmaz."""
    from borsa_asistani import cli

    store = BarStore(get_settings().data_dir)
    results = cli._update_factors(Market.US, store)
    assert results and all(r.error for r in results)
    assert load_macro(get_settings().data_dir, Market.US) == []
    cli._update_macro(Market.US)  # hata loglanır, istisna fırlatılmaz


# --- makro ---------------------------------------------------------------------------------


FED = "observation_date,FEDFUNDS\n2026-09-01,3.75\n2026-10-01,3.88\n2026-11-01,.\n"


def _cpi_csv():
    days = pd.date_range("2025-01-01", periods=14, freq="MS")
    rows = "\n".join(f"{d:%Y-%m-%d},{100 + i}" for i, d in enumerate(days))
    return "observation_date,CPIAUCSL\n" + rows + "\n"


def test_fred_csv():
    series = parse_fred(FED)
    assert series.tolist() == [3.75, 3.88]  # "." boş değer
    with pytest.raises(DataSourceError):
        parse_fred("observation_date,FEDFUNDS\n")


def test_abd_makro():
    pages = {"FEDFUNDS": FED, "CPIAUCSL": _cpi_csv()}
    values = us_values(lambda url: pages[url.rsplit("=", 1)[1]])
    fed, cpi = values
    assert fed.value == 3.88 and fed.previous == 3.75 and fed.monthly
    assert cpi.as_of == date(2026, 2, 1)
    assert cpi.value == pytest.approx((113 / 101 - 1) * 100, abs=0.01)
    assert cpi.note.startswith("aylık %0,")


class FakeBorsapy:
    class TCMB:
        def history(self, rate_type):
            assert rate_type == "policy"
            return pd.DataFrame(
                {"borrowing": [None, None, None], "lending": [38.0, 37.0, 36.0]},
                index=pd.to_datetime(["2025-12-12", "2026-01-23", "2026-10-23"]),
            )

    class Inflation:
        def tufe(self, limit=None):
            return pd.DataFrame(
                {"YearlyInflation": [30.08, 29.77], "MonthlyInflation": [-0.2, 2.58]},
                index=pd.to_datetime(["2026-11-01", "2026-10-01"]),
            )


def test_turkiye_makro():
    rate, cpi = tr_values(FakeBorsapy())
    assert (rate.value, rate.previous, rate.as_of) == (36.0, 37.0, date(2026, 10, 23))
    assert not rate.monthly
    assert (cpi.value, cpi.previous) == (30.08, 29.77)
    assert cpi.note == "aylık -%0,20" and cpi.monthly


def test_makro_kaydi_ve_hata():
    data_dir = get_settings().data_dir
    saved = update_macro(data_dir, Market.BIST, fetch=lambda: tr_values(FakeBorsapy()))
    assert load_macro(data_dir, Market.BIST) == saved

    def broken():
        raise ConnectionError("yok")

    # kaynak erişilemezse son kayıt döner
    assert update_macro(data_dir, Market.BIST, fetch=broken) == saved
    assert load_macro(data_dir, Market.US) == []


# --- olaylar -------------------------------------------------------------------------------


class FakeKapTicker:
    news = pd.DataFrame(
        {
            "Date": ["16.12.2026 09:00:47", "15.12.2026 18:40:00", "bozuk"],
            "Title": ["Pay Alım Satım Bildirimi", "Finansal Rapor", "?"],
            "URL": ["https://kap/1", "https://kap/2", ""],
        }
    )
    earnings_dates = pd.DataFrame(
        {"EPS Estimate": [None, None]}, index=pd.to_datetime(["2020-03-11", "2099-03-11"])
    )


class FakeKap:
    def Ticker(self, symbol):
        return FakeKapTicker()


def test_kap_olaylari():
    events = ev.kap_events("THYAO", FakeKap())
    assert [e.kind for e in events] == [ev.KAP, ev.EARNINGS, ev.EARNINGS]
    assert events[0].moment == datetime(2026, 12, 16, 9, 0, 47)
    assert events[1].title == "Finansal Rapor" and events[1].url == "https://kap/2"
    assert events[2].title == "Bilanço (beklenen)"  # geçmişteki beklenen gün alınmaz
    assert events[2].moment == datetime(2099, 3, 11, 18, 30)


class FakeEarnings:
    def get_earnings_dates(self, limit):
        return pd.DataFrame(
            {
                "EPS Estimate": [2.92, 1.98],
                "Reported EPS": [None, 2.10],
                "Surprise(%)": [None, 5.8],
            },
            index=pd.DatetimeIndex(["2027-01-28 16:00", "2026-11-02 16:00"], tz="America/New_York"),
        )


class FakeYahooEarnings:
    def Ticker(self, symbol):
        return FakeEarnings()


def test_abd_bilanco_olaylari():
    upcoming, past = ev.us_events("AAPL", FakeYahooEarnings())
    assert upcoming.title == "Bilanço (beklenen; kâr beklentisi 2,92)"
    assert past.title == "Bilanço: hisse başı kâr 2,10 (beklenti 1,98, sürpriz +%5,8)"
    assert past.moment == datetime(2026, 11, 2, 16, 0)  # New York saati


def test_olay_kaydi_birikir_ve_yenilenir():
    data_dir = get_settings().data_dir
    now = [datetime(2026, 12, 16, 10, 0)]
    batches = [
        [
            ev.Event(datetime(2026, 12, 1, 9, 0), ev.KAP, "A"),
            ev.Event(datetime(2027, 3, 1, 18, 30), ev.EARNINGS, "Bilanço (beklenen)"),
        ],
        [
            ev.Event(datetime(2026, 12, 15, 9, 0), ev.KAP, "B"),
            ev.Event(datetime(2027, 3, 1, 18, 45), ev.EARNINGS, "Finansal Rapor"),
        ],
    ]
    calls = []

    def fetch(symbol):
        calls.append(symbol)
        return batches[len(calls) - 1]

    def get():
        return ev.get_events(data_dir, Market.BIST, "THYAO", fetch=fetch, now=lambda: now[0])

    assert [e.title for e in get()] == ["A", "Bilanço (beklenen)"]
    assert [e.title for e in get()] == ["A", "Bilanço (beklenen)"] and len(calls) == 1  # kayıt taze
    now[0] += ev.MAX_AGE + timedelta(minutes=1)
    # eski bildirim kalır, aynı günün bilanço kaydı gerçekleşenle değişir
    assert [e.title for e in get()] == ["A", "B", "Finansal Rapor"]

    def broken(symbol):
        raise ConnectionError("yok")

    now[0] += ev.MAX_AGE * 2
    stored = ev.get_events(data_dir, Market.BIST, "THYAO", fetch=broken, now=lambda: now[0])
    assert [e.title for e in stored] == ["A", "B", "Finansal Rapor"]
