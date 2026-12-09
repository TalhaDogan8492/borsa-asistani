from datetime import date

import pytest
from helpers import FakeSource, make_bars

from borsa_asistani.data.models import Market
from borsa_asistani.data.updater import UpdateStatus, update_many, update_symbol
from borsa_asistani.storage.bars import BarStore

FULL = make_bars(date(2026, 1, 5), date(2026, 2, 27))


@pytest.fixture
def store(tmp_path):
    return BarStore(tmp_path)


def test_ilk_indirme_tum_gecmis(store):
    src = FakeSource({"THYAO": FULL})
    result = update_symbol(src, store, "THYAO")
    assert result.status is UpdateStatus.NEW
    assert result.total == len(FULL)
    assert src.calls == [("THYAO", None)]


def test_kaldigi_yerden_devam(store):
    store.write(Market.BIST, "THYAO", FULL[FULL["date"] <= "2026-02-13"])
    src = FakeSource({"THYAO": FULL})
    result = update_symbol(src, store, "THYAO")
    assert result.status is UpdateStatus.UPDATED
    assert result.added == 10
    assert result.last == date(2026, 2, 27)
    # son kayıttan biraz geriden istenir (düzeltme kontrolü için)
    assert src.calls[0][1] < date(2026, 2, 13)
    assert store.read(Market.BIST, "THYAO").equals(FULL)


def test_yeni_gun_yoksa_degismez(store):
    store.write(Market.BIST, "THYAO", FULL)
    result = update_symbol(FakeSource({"THYAO": FULL}), store, "THYAO")
    assert result.status is UpdateStatus.UNCHANGED
    assert result.added == 0


def test_gecmis_duzeltilince_bastan_indirir(store):
    store.write(Market.BIST, "THYAO", FULL[FULL["date"] <= "2026-02-13"])
    adjusted = FULL.copy()
    adjusted[["open", "high", "low", "close"]] /= 2  # 1'e 1 bedelsiz
    src = FakeSource({"THYAO": adjusted})
    result = update_symbol(src, store, "THYAO")
    assert result.status is UpdateStatus.REFETCHED
    assert src.calls[-1] == ("THYAO", None)
    assert store.read(Market.BIST, "THYAO").equals(adjusted)


def test_full_kayitliyi_yok_sayar(store):
    store.write(Market.BIST, "THYAO", FULL.tail(3))
    src = FakeSource({"THYAO": FULL})
    result = update_symbol(src, store, "THYAO", full=True)
    assert result.status is UpdateStatus.REFETCHED
    assert result.total == len(FULL)


def test_hata_digerlerini_durdurmaz(store):
    src = FakeSource({"THYAO": FULL, "ASELS": FULL})
    src.fail.add("THYAO")
    seen = []
    results = update_many(src, store, ["THYAO", "ASELS"], on_result=seen.append)
    assert [r.status for r in results] == [UpdateStatus.FAILED, UpdateStatus.NEW]
    assert "bulunamadı" in results[0].error
    assert seen == results


def test_kaynakta_veri_yoksa_hata(store):
    src = FakeSource({"THYAO": FULL.head(0)})
    assert update_symbol(src, store, "THYAO").status is UpdateStatus.FAILED
