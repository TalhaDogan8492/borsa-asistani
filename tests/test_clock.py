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


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2026, 1, 1), False),  # Yılbaşı
        (date(2026, 3, 19), True),  # Ramazan Bayramı arifesi (yarım gün)
        (date(2026, 3, 20), False),  # Ramazan Bayramı
        (date(2026, 10, 29), False),  # Cumhuriyet Bayramı
    ],
)
def test_tatiller(day, expected):
    assert clock.is_trading_day(day) is expected


def test_tatil_adi():
    assert clock.holiday_name(date(2026, 1, 1)) == "Yılbaşı"
    assert clock.holiday_name(date(2026, 1, 5)) is None


def test_yarim_gun_erken_kapanir():
    assert clock.is_half_day(date(2026, 3, 19))
    assert clock.session_close(date(2026, 3, 19)) == clock.HALF_DAY_CLOSE
    assert clock.is_session_open(ist(2026, 3, 19, 12, 30))
    assert not clock.is_session_open(ist(2026, 3, 19, 13, 0))


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (ist(2026, 1, 5, 12, 0), date(2026, 1, 2)),  # Pazartesi seans içi -> Cuma
        (ist(2026, 1, 5, 18, 39), date(2026, 1, 2)),  # kapanış sonrası ama kesinleşmedi
        (ist(2026, 1, 5, 18, 40), date(2026, 1, 5)),  # kesinleşti
        (ist(2026, 1, 10, 12, 0), date(2026, 1, 9)),  # Cumartesi -> Cuma
        (ist(2026, 3, 19, 13, 10), date(2026, 3, 19)),  # yarım gün erken kesinleşir
        (ist(2026, 3, 23, 12, 0), date(2026, 3, 19)),  # bayram sonrası -> arife
    ],
)
def test_son_kesin_gun(moment, expected):
    assert clock.last_completed_session(moment) == expected


def test_islem_gunleri_ve_onceki_gun():
    assert len(clock.trading_days(date(2026, 1, 1), date(2026, 1, 9))) == 6  # 1 Ocak hariç
    assert clock.previous_trading_day(date(2026, 1, 2)) == date(2025, 12, 31)


# --- ABD (NYSE) takvimi -------------------------------------------------------------


def ny(*args) -> datetime:
    return datetime(*args, tzinfo=clock.NYSE_TZ)


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2026, 7, 3), False),  # Bağımsızlık Günü (4 Temmuz cumartesi, cuma tatil)
        (date(2026, 11, 26), False),  # Şükran Günü
        (date(2026, 4, 3), False),  # Kutsal Cuma
        (date(2026, 4, 23), True),  # BIST'te tatil, ABD'de değil
        (date(2026, 1, 1), False),
    ],
)
def test_abd_tatilleri(day, expected):
    assert clock.NYSE.is_trading_day(day) is expected


def test_abd_yarim_gun_ve_seans():
    assert clock.NYSE.session_close(date(2026, 11, 27)).hour == 13  # Şükran Günü ertesi
    assert clock.NYSE.is_session_open(ny(2026, 12, 14, 9, 30))
    assert not clock.NYSE.is_session_open(ny(2026, 12, 14, 9, 29))
    # İstanbul saatiyle verilen an New York'a çevrilir: 17:30 İstanbul = 09:30 New York (kış)
    assert clock.NYSE.is_session_open(ist(2026, 12, 14, 17, 30))


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (ny(2026, 12, 14, 16, 30), date(2026, 12, 11)),  # pazartesi kapanış sonrası, kesin değil
        (ny(2026, 12, 14, 17, 0), date(2026, 12, 14)),  # kesinleşti
        (ist(2026, 12, 15, 8, 0), date(2026, 12, 14)),  # İstanbul sabahı = New York gecesi
        (ny(2026, 11, 27, 14, 0), date(2026, 11, 27)),  # yarım gün erken kesinleşir
        (ny(2026, 11, 26, 20, 0), date(2026, 11, 25)),  # tatil -> önceki gün
    ],
)
def test_abd_son_kesin_gun(moment, expected):
    assert clock.NYSE.last_completed_session(moment) == expected


def test_takvimler_birbirinden_bagimsiz():
    # 23 Nisan yalnızca BIST'te tatil; 3 Nisan (Kutsal Cuma) yalnızca ABD'de
    assert len(clock.BIST.trading_days(date(2026, 4, 20), date(2026, 4, 24))) == 4
    assert len(clock.NYSE.trading_days(date(2026, 4, 20), date(2026, 4, 24))) == 5
    assert clock.NYSE.previous_trading_day(date(2026, 4, 6)) == date(2026, 4, 2)
    assert clock.BIST.previous_trading_day(date(2026, 4, 6)) == date(2026, 4, 3)
