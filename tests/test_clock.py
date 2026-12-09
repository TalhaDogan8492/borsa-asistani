from datetime import UTC, date, datetime

import pytest

from borsa_asistani.core import clock


def ist(*args) -> datetime:
    return datetime(*args, tzinfo=clock.BIST_TZ)


def test_now_istanbul_saatinde():
    assert clock.now().utcoffset() == ist(2026, 1, 5, 12).utcoffset()


def test_utc_istanbula_cevrilir():
    # İstanbul UTC+3: 07:00 UTC = 10:00 İstanbul
    assert clock.to_istanbul(datetime(2026, 1, 5, 7, 0, tzinfo=UTC)) == ist(2026, 1, 5, 10, 0)


def test_saat_dilimsiz_zaman_reddedilir():
    with pytest.raises(ValueError):
        clock.to_istanbul(datetime(2026, 1, 5, 12, 0))


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2026, 1, 5), True),  # Pazartesi
        (date(2026, 1, 9), True),  # Cuma
        (date(2026, 1, 10), False),  # Cumartesi
        (date(2026, 1, 11), False),  # Pazar
    ],
)
def test_islem_gunu(day, expected):
    assert clock.is_trading_day(day) is expected


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (ist(2026, 1, 5, 9, 59), False),  # açılıştan hemen önce
        (ist(2026, 1, 5, 10, 0), True),  # açılış
        (ist(2026, 1, 5, 18, 9), True),  # kapanış seansı
        (ist(2026, 1, 5, 18, 10), False),  # gün bitti
        (ist(2026, 1, 10, 12, 0), False),  # cumartesi
        (datetime(2026, 1, 5, 8, 0, tzinfo=UTC), True),  # 11:00 İstanbul
    ],
)
def test_seans_acik_mi(moment, expected):
    assert clock.is_session_open(moment) is expected
