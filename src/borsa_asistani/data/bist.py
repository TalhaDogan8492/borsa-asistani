"""BIST adaptörü: Borsa İstanbul hisse fiyatları (borsapy üzerinden).

borsapy fiyatları TradingView'dan alır; ücretsiz erişimde veri ~15 dakika
gecikmelidir. Günlük (swing) çalışma için sorun değil.

Önemli kararlar:
- **Bölünme/bedelsiz düzeltmeli fiyat** kullanılır (borsapy varsayılanı). Böylece
  bedelsiz günü fiyatın yarıya düşmesi "çöküş" gibi görünmez. Temettü düzeltmesi
  yapılmaz. Kaynak geçmişi yeniden düzeltirse güncelleyici bunu fark edip o
  hissenin geçmişini baştan indirir.
- **Kesinleşmemiş mum atılır:** Seans sürerken bugünün mumu henüz bitmemiştir.
  Bunu kaydetmek analizleri yanıltır; bu yüzden yalnızca kesinleşmiş günler döner
  (bkz. `clock.last_completed_session`).
- **Nazik istek:** Kaynağı yormamak için istekler arasında kısa bir bekleme vardır.

Not: borsapy 0.7 ve sonrası PyPI'dan kaldırılmış bir pakete bağımlı olduğu için
0.6 sürümüne sabitlendi. borsapy yalnızca kişisel kullanım ve eğitim amaçlıdır.
"""

import time
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

import pandas as pd

from borsa_asistani.core import clock
from borsa_asistani.core.logger import get_logger
from borsa_asistani.data.base import DataSourceError
from borsa_asistani.data.models import Instrument, Market, empty_bars, validate_bars

log = get_logger(__name__)

_COLUMN_MAP = {"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"}


class BistSource:
    """Borsa İstanbul hisseleri için veri kaynağı."""

    name = "borsapy"
    market = Market.BIST

    def __init__(
        self,
        universe: str = "XU100",
        client: Any = None,
        min_interval: float = 0.5,
        now: Callable[[], datetime] = clock.now,
        market: Market = Market.BIST,
    ):
        """
        Args:
            universe: Takip edilecek hisseleri belirleyen endeks (XU100, XU030...).
            client: borsapy modülü. Testlerde sahtesi verilir; verilmezse gerçeği yüklenir.
            min_interval: İki istek arasındaki en kısa süre (saniye).
            now: Şu anki zamanı veren fonksiyon (testlerde sabitlenir).
            market: Verinin depoda hangi pazar altında tutulacağı. Endeks verisi
                (XU100 gibi) aynı kaynaktan `Market.INDEX` ile çekilir.
        """
        self.market = market
        self.universe = universe
        self._client = client
        self.min_interval = min_interval
        self._now = now
        self._last_request = 0.0

    @property
    def client(self) -> Any:
        # borsapy büyük bir kütüphane; yalnızca gerçekten veri çekerken yüklenir
        if self._client is None:
            import borsapy

            self._client = borsapy
        return self._client

    def _throttle(self) -> None:
        wait = self.min_interval - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def list_instruments(self) -> list[Instrument]:
        """Seçilen endeksin (varsayılan BIST 100) hisseleri."""
        self._throttle()
        try:
            components = self.client.Index(self.universe).components
        except Exception as exc:
            raise DataSourceError(f"{self.universe} bileşenleri alınamadı: {exc}") from exc
        if not components:
            raise DataSourceError(f"{self.universe} için bileşen listesi boş geldi")
        return [
            Instrument(symbol=item["symbol"], name=item.get("name", ""), market=self.market)
            for item in components
        ]

    def fetch_sector(self, symbol: str) -> str | None:
        """Hissenin sektörü (ör. "ULAŞTIRMA VE DEPOLAMA"); bilinmiyorsa None."""
        self._throttle()
        try:
            info = self.client.Ticker(symbol).info
            sector = info.get("sector") if hasattr(info, "get") else None
        except Exception as exc:
            raise DataSourceError(f"{symbol} sektörü alınamadı: {exc}") from exc
        return str(sector).strip() or None if sector else None

    def fetch_bars(self, symbol: str, start: date | None = None) -> pd.DataFrame:
        """`start` gününden (verilmezse en eski günden) bugüne kesinleşmiş günlük fiyatlar."""
        self._throttle()
        try:
            ticker = self.client.Ticker(symbol)
            if start is None:
                raw = ticker.history(period="max", interval="1d")
            else:
                raw = ticker.history(start=start.isoformat(), interval="1d")
        except Exception as exc:
            raise DataSourceError(f"{symbol} fiyatları alınamadı: {exc}") from exc

        bars = self._normalize(raw)
        cutoff = pd.Timestamp(clock.last_completed_session(self._now()))
        dropped = int((bars["date"] > cutoff).sum())
        if dropped:
            log.debug("%s: kesinleşmemiş %d mum atıldı", symbol, dropped)
        bars = bars[bars["date"] <= cutoff]
        if start is not None:
            bars = bars[bars["date"] >= pd.Timestamp(start)]
        return bars.reset_index(drop=True)

    @staticmethod
    def _normalize(raw: pd.DataFrame) -> pd.DataFrame:
        if raw is None or raw.empty:
            return empty_bars()
        frame = raw.rename(columns=_COLUMN_MAP)
        index = pd.DatetimeIndex(raw.index)
        if index.tz is not None:
            # Mum zamanı İstanbul saatine çevrilip yalnızca gün kısmı alınır
            index = index.tz_convert(clock.BIST_TZ).tz_localize(None)
        frame["date"] = index.normalize()
        return validate_bars(frame.reset_index(drop=True))
