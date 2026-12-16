from datetime import date

import pandas as pd
from helpers import make_bars

from borsa_asistani.data.models import validate_bars
from borsa_asistani.data.quality import Severity, check_bars

CLEAN = make_bars(date(2026, 1, 5), date(2026, 2, 27))


def kinds(issues):
    return {issue.kind for issue in issues}


def test_temiz_veri():
    assert check_bars(CLEAN, expected_last=date(2026, 2, 27)) == []


def test_bos_veri_hata():
    issues = check_bars(CLEAN.head(0))
    assert issues[0].severity is Severity.ERROR


def test_eksik_gun():
    bars = CLEAN[CLEAN["date"] != "2026-01-14"]
    (issue,) = check_bars(bars)
    assert issue.kind == "eksik_gun"
    assert issue.dates == (date(2026, 1, 14),)


def test_tatilde_veri():
    extra = CLEAN.head(1).assign(date=pd.Timestamp("2026-01-01"))  # Yılbaşı
    bars = validate_bars(pd.concat([extra, CLEAN]))
    assert "tatil_verisi" in kinds(check_bars(bars))


def test_sifir_hacim():
    bars = CLEAN.copy()
    bars.loc[3, "volume"] = 0
    assert "sifir_hacim" in kinds(check_bars(bars))


def test_sicrama():
    bars = CLEAN.copy()
    bars.loc[10:, ["open", "high", "low", "close"]] *= 2
    issue = next(i for i in check_bars(bars) if i.kind == "sicrama")
    assert issue.dates == (bars["date"].iloc[10].date(),)


def test_sabit_fiyat():
    bars = CLEAN.copy()
    bars.loc[5:9, ["open", "high", "low", "close"]] = [100, 101, 99, 100]
    assert "sabit_fiyat" in kinds(check_bars(bars))


def test_guncel_degil():
    issue = check_bars(CLEAN, expected_last=date(2026, 3, 6))[-1]
    assert issue.kind == "guncel_degil"
    assert "5 işlem günü" in issue.message


def test_abd_takvimiyle_denetlenir():
    from borsa_asistani.core import clock

    # 23 Nisan BIST'te tatil, ABD'de işlem günü: ABD verisinde eksik sayılmamalı, tersi de
    days = clock.NYSE.trading_days(date(2026, 4, 20), date(2026, 4, 24))
    bars = validate_bars(
        pd.DataFrame(
            {
                "date": pd.to_datetime(days),
                "open": 10.0,
                "high": 11.0,
                "low": 9.0,
                "close": [10.0, 10.1, 10.2, 10.3, 10.4],
                "volume": 100.0,
            }
        )
    )
    assert check_bars(bars, calendar=clock.NYSE) == []
    assert "tatil_verisi" in kinds(check_bars(bars))  # BIST takvimiyle bakılırsa
