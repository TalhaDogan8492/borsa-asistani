from datetime import date

import pytest
from helpers import make_bars

from borsa_asistani.data.models import Market
from borsa_asistani.storage.bars import BarStore


@pytest.fixture
def store(tmp_path):
    return BarStore(tmp_path)


def test_yaz_oku(store):
    bars = make_bars(date(2026, 1, 5), date(2026, 1, 30))
    assert store.write(Market.BIST, "THYAO", bars) == len(bars)
    assert store.read(Market.BIST, "THYAO").equals(bars)
    assert store.last_date(Market.BIST, "THYAO") == date(2026, 1, 30)


def test_kayit_yoksa_bos(store):
    assert store.read(Market.BIST, "YOK").empty
    assert store.last_date(Market.BIST, "YOK") is None
    assert store.symbols(Market.BIST) == []


def test_tarih_araligi(store):
    store.write(Market.BIST, "THYAO", make_bars(date(2026, 1, 5), date(2026, 1, 30)))
    part = store.read(Market.BIST, "THYAO", start=date(2026, 1, 12), end=date(2026, 1, 16))
    assert len(part) == 5


def test_birlestirirken_yeni_deger_gecerli(store):
    store.write(Market.BIST, "THYAO", make_bars(date(2026, 1, 5), date(2026, 1, 16)))
    newer = make_bars(date(2026, 1, 14), date(2026, 1, 23), first_close=500)
    total = store.write(Market.BIST, "THYAO", newer)
    bars = store.read(Market.BIST, "THYAO")
    assert total == len(bars) == 15
    assert bars.set_index("date").loc["2026-01-14", "close"] == 500


def test_replace_eskiyi_siler(store):
    store.write(Market.BIST, "THYAO", make_bars(date(2026, 1, 5), date(2026, 1, 30)))
    assert (
        store.write(
            Market.BIST, "THYAO", make_bars(date(2026, 1, 26), date(2026, 1, 30)), replace=True
        )
        == 5
    )


def test_gecici_dosya_kalmaz(store):
    store.write(Market.BIST, "THYAO", make_bars(date(2026, 1, 5), date(2026, 1, 9)))
    files = [p.name for p in store.path(Market.BIST, "THYAO").parent.iterdir()]
    assert files == ["THYAO.parquet"]


def test_ozet(store):
    store.write(Market.BIST, "THYAO", make_bars(date(2026, 1, 5), date(2026, 1, 9)))
    store.write(Market.BIST, "ASELS", make_bars(date(2026, 1, 7), date(2026, 1, 9)))
    summary = store.summary(Market.BIST)
    assert [s.symbol for s in summary] == ["ASELS", "THYAO"]
    assert summary[1].first == date(2026, 1, 5)
    assert summary[1].rows == 5


def test_sql_sorgusu(store):
    store.write(Market.BIST, "THYAO", make_bars(date(2026, 1, 5), date(2026, 1, 9)))
    store.write(Market.BIST, "ASELS", make_bars(date(2026, 1, 5), date(2026, 1, 9), first_close=50))
    result = store.query(
        "SELECT market, symbol, count(*) AS n, max(close) AS top FROM bars "
        "GROUP BY ALL ORDER BY symbol"
    )
    assert result["symbol"].tolist() == ["ASELS", "THYAO"]
    assert result["market"].tolist() == ["BIST", "BIST"]
    assert result["n"].tolist() == [5, 5]
    assert result["top"].tolist() == [54.0, 104.0]


def test_bos_depoda_sql(store):
    assert store.query("SELECT count(*) AS n FROM bars")["n"].iloc[0] == 0
