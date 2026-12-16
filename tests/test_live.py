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
