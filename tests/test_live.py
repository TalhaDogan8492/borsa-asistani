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
