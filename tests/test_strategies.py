from datetime import date

import numpy as np
import pandas as pd
import pytest
from helpers import make_bars

from borsa_asistani.strategies import STRATEGIES, MeanReversion, TrendFollowing, get_strategy
from borsa_asistani.strategies.base import SIGNAL_COLUMNS, hold_from_rules


def series(values):
    return pd.Series(values, dtype="boolean")


def test_kurallardan_pozisyon():
    entry = series([False, True, False, False, False, True])
    exit_ = series([False, False, False, True, False, True])
    assert hold_from_rules(entry, exit_).tolist() == [False, True, True, False, False, True]


def test_kayitli_stratejiler():
    assert set(STRATEGIES) == {"trend", "donus"}
    assert isinstance(get_strategy("TREND"), TrendFollowing)
    with pytest.raises(ValueError, match="Seçenekler"):
        get_strategy("yok")


def test_trend_parametre_denetimi():
    with pytest.raises(ValueError):
        TrendFollowing(fast=200, slow=50)


@pytest.mark.parametrize("cls", [TrendFollowing, MeanReversion])
def test_sinyal_bicimi(cls):
    bars = make_bars(date(2024, 1, 1), date(2025, 12, 31))
    signals = cls().signals(bars)
    assert list(signals.columns) == SIGNAL_COLUMNS
    assert len(signals) == len(bars)
    assert signals["hold"].dtype == bool


def test_trend_yukselen_piyasada_tutar_dusende_tutmaz():
    up = make_bars(date(2024, 1, 1), date(2025, 12, 31), first_close=100, step=0.5)
    down = make_bars(date(2024, 1, 1), date(2025, 12, 31), first_close=400, step=-0.5)
    strategy = TrendFollowing()
    assert not strategy.signals(up)["hold"].iloc[:199].any()  # ısınma süresince sinyal yok
    assert strategy.signals(up)["hold"].iloc[-1]
    assert not strategy.signals(down)["hold"].any()


def test_donus_sert_dususte_alir_toparlaninca_satar():
    bars = make_bars(date(2024, 1, 1), date(2025, 6, 30), first_close=100, step=0.2)
    closes = bars["close"].to_numpy().copy()
    n = len(closes)
    closes[n - 6 : n - 3] -= [3, 6, 9]  # üç gün sert düşüş (trend hâlâ yukarı)
    closes[n - 3 :] += 0  # sonra trende geri dönüş
    bars = bars.assign(close=closes, open=closes, high=closes + 1, low=closes - 1)
    hold = MeanReversion().signals(bars)["hold"].to_numpy()
    assert hold[n - 5] or hold[n - 4]  # düşüş sırasında alım sinyali
    assert not hold[-1]  # toparlanınca çıkış


def test_gelecege_bakmaz():
    rng = np.random.default_rng(7)
    bars = make_bars(date(2022, 1, 1), date(2025, 12, 31))
    noise = rng.normal(0, 1, len(bars)).cumsum()
    bars = bars.assign(
        close=bars["close"] + noise,
        open=bars["close"] + noise,
        high=bars["close"] + noise + 2,
        low=bars["close"] + noise - 2,
    )
    for cls in (TrendFollowing, MeanReversion):
        full = cls().signals(bars)
        part = cls().signals(bars.iloc[:600])
        pd.testing.assert_frame_equal(full.iloc[:600], part)
