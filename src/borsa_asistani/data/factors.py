"""Etken serileri: hisse hareketlerini açıklamakta kullanılan kur, emtia ve faiz verisi.

Seriler Yahoo Finance'ten (`yfinance`) anahtar gerektirmeden alınır ve depoda
`ETKEN` klasöründe, hisselerle aynı biçimde tutulur (`bars/ETKEN/USDTRY.parquet`).
Analizde yalnızca kapanış kullanılır; döviz serilerinde Yahoo'nun en yüksek/en düşük
değerleri bazen açılış/kapanışı kapsamadığı için aralık kapanışı kapsayacak kadar
genişletilir (hisselerdeki gibi hata sayılmaz).

Günü bitmemiş mum atılmaz: BIST 18:00'de kapandığında kurun o anki değeri, aynı günün
hisse hareketini açıklamak için tam da istenen değerdir. Mum ertesi güncellemede
kesinleşmiş değeriyle değişir (bkz. `data/updater.py`, örtüşen günler).

Piyasa getirisi (XU100, SPY) ve sektör getirisi bu serilerde yoktur: piyasa kıyaslama
serisinden, sektör ise aynı sektördeki diğer hisselerden hesaplanır (bkz.
`analysis/factors.py`).
"""

import time
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

import pandas as pd

from borsa_asistani.core.logger import get_logger
from borsa_asistani.core.markets import Market
from borsa_asistani.data.base import DataSourceError
from borsa_asistani.data.models import Instrument, empty_bars, validate_bars

log = get_logger(__name__)

#: Bundan eski etken verisi indirilmez (hisselerin başlangıcıyla uyumlu)
HISTORY_START = date(2010, 1, 1)

_COLUMN_MAP = {"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"}


@dataclass(frozen=True, slots=True)
class FactorSpec:
    #: Depodaki adı
    key: str
    #: Ekranda gösterilen ad
    title: str
    #: Yahoo Finance kodu
    ticker: str
    #: "return": günlük yüzde değişim (kur, emtia); "change": düzey farkı (faiz, puan)
    kind: Literal["return", "change"] = "return"


FACTORS: dict[str, FactorSpec] = {
    spec.key: spec
    for spec in (
        FactorSpec("USDTRY", "Dolar/TL", "TRY=X"),
        FactorSpec("EURTRY", "Euro/TL", "EURTRY=X"),
        FactorSpec("BRENT", "Brent petrol", "BZ=F"),
        FactorSpec("WTI", "Ham petrol (WTI)", "CL=F"),
        FactorSpec("ALTIN", "Altın (ons)", "GC=F"),
        FactorSpec("ABD10Y", "ABD 10 yıllık faiz", "^TNX", kind="change"),
        FactorSpec("DXY", "Dolar endeksi", "DX-Y.NYB"),
        FactorSpec("VIX", "VIX (korku endeksi)", "^VIX", kind="change"),
    )
}

#: Her piyasada hisse hareketlerini açıklamak için kullanılan etkenler (piyasa ve sektör
#: dışında). Birbirine çok benzeyen seriler (Dolar/TL ile Euro/TL) birlikte kullanılmaz;
#: regresyonda birbirinin etkisini bölüşüp ikisini de anlamsız gösterir.
MARKET_FACTORS: dict[Market, tuple[str, ...]] = {
    Market.BIST: ("USDTRY", "BRENT", "ALTIN"),
    Market.US: ("ABD10Y", "DXY", "WTI", "ALTIN"),
}


def factor_keys(market: Market | None = None) -> list[str]:
    """Bir piyasanın etkenleri; piyasa verilmezse tüm piyasalarınkiler (tekrarsız)."""
    markets = [market] if market is not None else list(MARKET_FACTORS)
    keys: list[str] = []
    for current in markets:
        keys.extend(k for k in MARKET_FACTORS.get(current, ()) if k not in keys)
    return keys


class FactorSource:
    """Etken serileri için veri kaynağı (`DataSource` arayüzü)."""

    name = "yfinance"
    market = Market.FACTOR

    def __init__(
        self,
        keys: list[str] | None = None,
        client: Any = None,
        min_interval: float = 0.5,
        history_start: date = HISTORY_START,
    ):
        """
        Args:
            keys: İndirilecek etkenler (verilmezse tüm piyasalarınkiler).
            client: yfinance modülü; testlerde sahtesi verilir.
            min_interval: İki istek arasındaki en kısa süre (saniye).
            history_start: Tüm geçmiş istendiğinde başlanacak gün.
        """
        self.keys = keys if keys is not None else factor_keys()
        unknown = [k for k in self.keys if k not in FACTORS]
        if unknown:
            raise ValueError(f"Bilinmeyen etken: {', '.join(unknown)}")
        self._client = client
        self.min_interval = min_interval
        self.history_start = history_start
        self._last_request = 0.0

    @property
    def client(self) -> Any:
        if self._client is None:
            import yfinance

            self._client = yfinance
        return self._client

    def _throttle(self) -> None:
        wait = self.min_interval - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def list_instruments(self) -> list[Instrument]:
        return [Instrument(k, FACTORS[k].title, Market.FACTOR) for k in self.keys]

    def fetch_bars(self, symbol: str, start: date | None = None) -> pd.DataFrame:
        spec = FACTORS.get(symbol)
        if spec is None:
            raise DataSourceError(f"Bilinmeyen etken: {symbol}")
        self._throttle()
        try:
            raw = self.client.Ticker(spec.ticker).history(
                start=(start or self.history_start).isoformat(),
                interval="1d",
                auto_adjust=False,
                actions=False,
            )
        except Exception as exc:
            raise DataSourceError(f"{spec.title} verisi alınamadı: {exc}") from exc
        bars = normalize(raw)
        if start is not None:
            bars = bars[bars["date"] >= pd.Timestamp(start)]
        return bars.reset_index(drop=True)


def normalize(raw: pd.DataFrame | None) -> pd.DataFrame:
    """Yahoo tablosunu standart biçime getirir; aralığı açılış/kapanışı kapsayacak kadar açar."""
    if raw is None or raw.empty:
        return empty_bars()
    frame = raw.rename(columns=_COLUMN_MAP)
    if "close" not in frame.columns:
        raise DataSourceError("Kapanış sütunu yok")
    index = pd.DatetimeIndex(raw.index)
    if index.tz is not None:
        index = index.tz_localize(None)
    frame = frame.assign(date=index.normalize()).reset_index(drop=True)
    frame = frame[frame["close"].notna() & (frame["close"] > 0)].copy()
    for column in ("open", "high", "low"):
        if column not in frame.columns:
            frame[column] = frame["close"]
        frame[column] = frame[column].where(frame[column] > 0, frame["close"])
    prices = frame[["open", "high", "low", "close"]]
    frame = frame.assign(
        high=prices.max(axis=1),
        low=prices.min(axis=1),
        volume=frame.get("volume", pd.Series(0.0, index=frame.index)).fillna(0.0),
    )
    return validate_bars(frame)
