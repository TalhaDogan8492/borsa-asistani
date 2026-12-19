"""Gerçek kaynağa bağlanan testler. Varsayılan kapalı: `uv run pytest -m live`"""

from datetime import timedelta

import pytest

from borsa_asistani.core import clock
from borsa_asistani.data.bist import BistSource
from borsa_asistani.data.quality import check_bars

pytestmark = pytest.mark.live


def test_bist100_bilesenleri():
    instruments = BistSource().list_instruments()
    assert 90 <= len(instruments) <= 110
    assert "THYAO" in {i.symbol for i in instruments}


def test_thyao_son_aylar_takvimle_uyumlu():
    expected = clock.last_completed_session()
    bars = BistSource().fetch_bars("THYAO", start=expected - timedelta(days=90))
    assert not bars.empty
    assert bars["date"].iloc[-1].date() == expected
    # Tatil takvimi ile gerçek veri uyuşmalı: eksik gün, tatilde veri olmamalı
    assert check_bars(bars, expected_last=expected) == []


def test_sp500_listesi():
    from borsa_asistani.data.us import UsSource

    instruments = UsSource().list_instruments()
    assert 495 <= len(instruments) <= 510
    symbols = {i.symbol for i in instruments}
    assert {"AAPL", "MSFT", "BRK-B"} <= symbols
    assert all(i.sector for i in instruments)


def test_aapl_son_aylar_abd_takvimiyle_uyumlu():
    from borsa_asistani.data.us import UsSource

    expected = clock.NYSE.last_completed_session()
    bars = UsSource().fetch_bars("AAPL", start=expected - timedelta(days=90))
    assert not bars.empty
    assert bars["date"].iloc[-1].date() == expected
    issues = check_bars(bars, expected_last=expected, calendar=clock.NYSE)
    assert [i for i in issues if i.kind in ("eksik_gun", "tatil_verisi", "guncel_degil")] == []


def test_etken_serileri():
    from borsa_asistani.data.factors import FactorSource, factor_keys

    source = FactorSource(min_interval=0.2)
    for key in factor_keys():
        bars = source.fetch_bars(key, start=clock.today() - timedelta(days=30))
        assert len(bars) >= 10, key
        assert (bars["date"].dt.date < clock.today() + timedelta(days=1)).all()


def test_makro_veriler():
    from borsa_asistani.data.macro import tr_values, us_values

    rate, cpi = tr_values()
    assert 0 < rate.value < 100 and rate.previous is not None
    assert 0 < cpi.value < 200 and cpi.as_of > clock.today() - timedelta(days=120)
    fed, us_cpi = us_values()
    assert 0 <= fed.value < 20 and -5 < us_cpi.value < 20


def test_sirket_olaylari():
    from borsa_asistani.data.events import kap_events, us_events

    kap = kap_events("THYAO")
    assert kap and all(e.title for e in kap)
    assert any(e.url.startswith("https://www.kap.org.tr/") for e in kap)
    earnings = us_events("AAPL")
    assert any("hisse başı kâr" in e.title for e in earnings)


def test_gun_ici_fiyatlar():
    from borsa_asistani.core.markets import Market, spec
    from borsa_asistani.data.intraday import IntradaySource

    for market, symbols in (
        (Market.BIST, ["THYAO", "XU100"]),
        (Market.US, ["AAPL", "BRK-B", "SPY"]),
    ):
        prices = IntradaySource().fetch(symbols, market)
        assert sorted(prices) == sorted(symbols)
        last = spec(market).calendar.last_completed_session()
        for symbol in symbols:
            day = prices[symbol].on(last)
            assert len(day) > 10, symbol
            assert day.index[0].time() <= spec(market).calendar.close_time
