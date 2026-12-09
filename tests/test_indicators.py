import numpy as np
import pandas as pd
import pytest

from borsa_asistani.analysis import indicators as ind


def test_sma():
    result = ind.sma(pd.Series([1.0, 2, 3, 4, 5]), 3)
    assert result.isna().tolist() == [True, True, False, False, False]
    assert result.iloc[2:].tolist() == [2.0, 3.0, 4.0]


def test_ema_sabit_seride_sabit():
    result = ind.ema(pd.Series([5.0] * 30), 10)
    assert result.iloc[:9].isna().all()
    assert result.iloc[9:].eq(5.0).all()


def test_rsi_bilinen_deger():
    # StockCharts'ın RSI hesaplama örneği (Wilder yöntemi) ve yayımlanan sonuçları
    close = pd.Series(
        [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08,
         45.89, 46.03, 45.61, 46.28, 46.28, 46.00, 46.03, 46.41, 46.22, 45.64]
    )  # fmt: skip
    result = ind.rsi(close, 14)
    assert result.iloc[:14].isna().all()
    # Yayımlanan tablo ara ortalamaları 2 haneye yuvarladığı için ~0.07 puan sapar
    expected = [70.53, 66.32, 66.55, 69.41, 66.36, 57.97]
    assert result.iloc[14:].tolist() == pytest.approx(expected, abs=0.1)
    # Yuvarlamasız kesin hesap
    assert result.iloc[14] == pytest.approx(70.464, abs=0.001)


def test_rsi_uclar():
    assert ind.rsi(pd.Series(np.arange(1.0, 40)), 14).iloc[-1] == 100.0  # hep yükseliş
    assert ind.rsi(pd.Series(np.arange(40.0, 1, -1)), 14).iloc[-1] == pytest.approx(0.0)


def test_macd_histogram():
    close = pd.Series(np.linspace(10, 30, 60))
    result = ind.macd(close)
    valid = result.dropna()
    assert not valid.empty
    assert (valid["hist"] - (valid["macd"] - valid["signal"])).abs().max() < 1e-12
    assert (valid["macd"] > 0).all()  # yükselen trendde hızlı EMA yavaş EMA'nın üstünde


def test_atr_bosluklari_hesaba_katar():
    bars = pd.DataFrame({"high": [11.0, 21.0], "low": [9.0, 19.0], "close": [10.0, 20.0]})
    tr = ind.true_range(bars)
    assert tr.tolist() == [2.0, 11.0]  # ikinci gün önceki kapanıştan 11 puan yukarı boşluk
    assert ind.atr(pd.concat([bars] * 10, ignore_index=True), 14).notna().iloc[-1]


def test_roc_ve_hacim_orani():
    assert ind.roc(pd.Series([100.0, 110.0, 121.0]), 2).iloc[-1] == pytest.approx(0.21)
    ratio = ind.volume_ratio(pd.Series([10.0, 10.0, 10.0, 20.0]), 3)
    assert ratio.iloc[-1] == pytest.approx(20 / (40 / 3))


def test_gelecege_bakmaz():
    close = pd.Series(np.random.default_rng(1).normal(100, 5, 300))
    full = ind.rsi(close, 14)
    partial = ind.rsi(close.iloc[:200], 14)
    pd.testing.assert_series_equal(full.iloc[:200], partial)
