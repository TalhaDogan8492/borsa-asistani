"""Teknik indikatörler.

Hepsi saf pandas ile yazılmıştır ve yalnızca o güne kadarki veriyi kullanır
(geleceğe bakmaz). Hesap için yeterli geçmiş yoksa değer NaN olur.

RSI ve ATR, J. Welles Wilder'ın özgün yumuşatmasıyla (alpha = 1/n) hesaplanır;
TradingView ve çoğu platformla aynı sonucu verir.
"""

import numpy as np
import pandas as pd


def sma(series: pd.Series, n: int) -> pd.Series:
    """Basit hareketli ortalama."""
    return series.rolling(n, min_periods=n).mean()


def ema(series: pd.Series, n: int) -> pd.Series:
    """Üssel hareketli ortalama (ilk değer SMA ile başlatılmaz; pandas varsayılanı)."""
    return series.ewm(span=n, adjust=False, min_periods=n).mean()


def _wilder(series: pd.Series, n: int) -> pd.Series:
    """Wilder yumuşatması (RMA): ilk değer ilk `n` değerin ortalaması, sonrası
    `önceki + (yeni - önceki) / n`. pandas `ewm` ilk değeri tohum aldığı için
    kısa serilerde farklı sonuç verir; bu yüzden elle hesaplanır.
    """
    values = series.to_numpy(dtype="float64")
    out = np.full(len(values), np.nan)
    valid = np.flatnonzero(~np.isnan(values))
    if len(valid) >= n:
        start = valid[0]
        seed = start + n - 1
        if not np.isnan(values[start : seed + 1]).any():
            out[seed] = values[start : seed + 1].mean()
            for i in range(seed + 1, len(values)):
                out[i] = out[i - 1] + (values[i] - out[i - 1]) / n
    return pd.Series(out, index=series.index)


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    """Göreceli güç endeksi (0-100)."""
    change = close.diff()
    gain = _wilder(change.clip(lower=0), n)
    loss = _wilder(-change.clip(upper=0), n)
    result = 100 - 100 / (1 + gain / loss)
    # Hiç düşüş yoksa RSI 100'dür (0'a bölme NaN/inf üretmesin)
    result = result.where(loss != 0, 100.0)
    return result.where(gain.notna())


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    """MACD çizgisi, sinyal çizgisi ve histogram."""
    line = ema(close, fast) - ema(close, slow)
    signal_line = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return pd.DataFrame({"macd": line, "signal": signal_line, "hist": line - signal_line})


def true_range(bars: pd.DataFrame) -> pd.Series:
    """Gerçek aralık: gün içi aralık ve önceki kapanışa göre boşluklar dahil."""
    prev_close = bars["close"].shift()
    ranges = pd.concat(
        [
            bars["high"] - bars["low"],
            (bars["high"] - prev_close).abs(),
            (bars["low"] - prev_close).abs(),
        ],
        axis=1,
    )
    return ranges.max(axis=1, skipna=False).fillna(bars["high"] - bars["low"])


def atr(bars: pd.DataFrame, n: int = 14) -> pd.Series:
    """Ortalama gerçek aralık (oynaklık ölçüsü, fiyat biriminde)."""
    return _wilder(true_range(bars), n)


def roc(close: pd.Series, n: int) -> pd.Series:
    """`n` günlük getiri (momentum), ör. 0.12 = %12."""
    return close / close.shift(n) - 1


def volume_ratio(volume: pd.Series, n: int = 20) -> pd.Series:
    """Bugünkü hacmin son `n` günün ortalamasına oranı (1'den büyük = ortalamanın üstü)."""
    return volume / sma(volume, n)
