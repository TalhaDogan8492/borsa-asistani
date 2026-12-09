import pandas as pd
import pytest

from borsa_asistani.data.models import BAR_COLUMNS, BarValidationError, empty_bars, validate_bars


def raw(**overrides):
    frame = pd.DataFrame(
        {
            "date": ["2026-01-06", "2026-01-05"],
            "open": [10, 11],
            "high": [12, 12],
            "low": [9, 10],
            "close": [11, 11.5],
            "volume": [100, 200],
            "fazla": ["x", "y"],
        }
    )
    for key, value in overrides.items():
        frame[key] = value
    return frame


def test_standart_bicime_getirir():
    bars = validate_bars(raw())
    assert list(bars.columns) == BAR_COLUMNS
    assert str(bars["date"].dtype) == "datetime64[ns]"
    assert bars["date"].is_monotonic_increasing
    assert all(str(bars[c].dtype) == "float64" for c in BAR_COLUMNS[1:])


def test_saat_dilimli_tarih_gune_cevrilir():
    dates = pd.to_datetime(["2026-01-05 09:00", "2026-01-06 09:00"]).tz_localize("Europe/Istanbul")
    bars = validate_bars(raw(date=dates))
    assert bars["date"].dt.tz is None
    assert bars["date"].iloc[0] == pd.Timestamp("2026-01-05")


def test_ayni_gun_son_satir_gecerli():
    frame = raw(date=["2026-01-05", "2026-01-05"])
    bars = validate_bars(frame)
    assert len(bars) == 1
    assert bars["close"].iloc[0] == 11.5


def test_bos_tablo():
    assert validate_bars(empty_bars()).empty


@pytest.mark.parametrize(
    "overrides",
    [
        {"close": [None, 11.5]},  # eksik değer
        {"low": [0, 10]},  # sıfır fiyat
        {"volume": [-1, 200]},  # negatif hacim
        {"high": [10.5, 12]},  # en yüksek < kapanış
        {"low": [11.5, 10]},  # en düşük > kapanış
    ],
)
def test_bozuk_veri_reddedilir(overrides):
    with pytest.raises(BarValidationError):
        validate_bars(raw(**overrides))


def test_eksik_sutun_reddedilir():
    with pytest.raises(BarValidationError, match="volume"):
        validate_bars(raw().drop(columns="volume"))
