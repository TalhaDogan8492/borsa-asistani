"""Gün içi fiyatlar (5 dakikalık), BIST ve ABD için Yahoo Finance'ten.

Yalnızca gün içi uyarılarda kullanılır; depoya yazılmaz (günlük fiyatların kaynağı
değişmez). BIST fiyatları ~15 dakika gecikmelidir, ABD fiyatları neredeyse anlıktır.

Temettü ve bölünme günlerinde fiyat düşük açılır ama yatırımcı zarar etmez (ör. DOAS
2025-05-20: %12 temettü). Yahoo'nun o gün için bildirdiği temettü ve bölünme de alınır ki
bunlar düşüş sanılmasın.
"""

from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import pandas as pd

from borsa_asistani.core.logger import get_logger
from borsa_asistani.core.markets import Market, spec

log = get_logger(__name__)

#: Bir mumun süresi; mumun zamanı başlangıcıdır
BAR = timedelta(minutes=5)
_INTERVAL = "5m"
#: Önceki işlem gününü de kapsasın (uzun tatiller dahil; Yahoo işlem günü sayar)
_PERIOD = "5d"
_WORKERS = 4


@dataclass(frozen=True, slots=True)
class Intraday:
    """Bir hissenin son günlerdeki 5 dakikalık fiyatları.

    `closes`: mum başlangıcına göre (piyasanın yerel saati) sıralı fiyatlar; son mum
    henüz bitmemiş olabilir. `dividends` ve `splits` gün -> değer.
    """

    closes: pd.Series
    dividends: dict[date, float]
    splits: dict[date, float]

    def on(self, day: date) -> pd.Series:
        return self.closes[self.closes.index.date == day]


class IntradaySource:
    """Yahoo Finance'ten gün içi fiyatlar."""

    def __init__(self, client: Any = None):
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            import yfinance

            self._client = yfinance
        return self._client

    @staticmethod
    def ticker(symbol: str, market: Market) -> str:
        """Yahoo'daki kod: BIST hisse ve endekslerine `.IS` eklenir."""
        return f"{symbol}.IS" if market is Market.BIST else symbol

    def fetch(self, symbols: Iterable[str], market: Market) -> dict[str, Intraday]:
        """Hisselerin fiyatları; alınamayanlar sonuçta yer almaz (loglanır)."""
        names = list(dict.fromkeys(symbols))
        client = self.client  # iş parçacıkları aynı anda yüklemesin

        def one(symbol: str) -> Intraday | None:
            try:
                raw = client.Ticker(self.ticker(symbol, market)).history(
                    period=_PERIOD, interval=_INTERVAL, auto_adjust=False, actions=True
                )
                return _parse(raw, market)
            except Exception as exc:  # bir hissedeki sorun diğerlerini durdurmasın
                log.warning("%s gün içi fiyatı alınamadı: %s", symbol, exc)
                return None

        with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
            results = list(pool.map(one, names))
        return {s: r for s, r in zip(names, results, strict=True) if r is not None}


def _parse(raw: pd.DataFrame | None, market: Market) -> Intraday | None:
    if raw is None or raw.empty:
        return None
    frame = raw.sort_index()
    index = pd.DatetimeIndex(frame.index)
    tz = spec(market).calendar.tz
    frame.index = index.tz_localize(tz) if index.tz is None else index.tz_convert(tz)
    closes = frame["Close"].astype("float64")
    closes = closes[closes > 0]  # işlem olmayan aralıklar boş gelir
    if closes.empty:
        return None

    def daily(column: str) -> dict[date, float]:
        if column not in frame:
            return {}
        values = frame[column].fillna(0.0)
        values = values[values != 0]
        return {stamp.date(): float(value) for stamp, value in values.items()}

    return Intraday(closes, daily("Dividends"), daily("Stock Splits"))
