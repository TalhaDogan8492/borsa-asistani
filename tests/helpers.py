"""Testlerde ortak kullanılan sahte veri üreticileri."""

import math
from datetime import date

import pandas as pd

from borsa_asistani.core import clock
from borsa_asistani.data.models import Instrument, Market, validate_bars


def make_bars(
    start: date,
    end: date,
    first_close: float = 100.0,
    step: float = 1.0,
    calendar: clock.TradingCalendar = clock.BIST,
):
    """`start`-`end` arasındaki her işlem günü (verilen takvimde) için düzgün, geçerli fiyatlar."""
    days = calendar.trading_days(start, end)
    closes = [first_close + i * step for i in range(len(days))]
    return validate_bars(
        pd.DataFrame(
            {
                "date": pd.to_datetime(days),
                "open": closes,
                "high": [c + 1 for c in closes],
                "low": [c - 1 for c in closes],
                "close": closes,
                "volume": [1_000_000.0] * len(days),
            }
        )
    )


def wave_bars(
    start: date,
    end: date,
    base: float = 100.0,
    period: float = 60.0,
    phase=0.0,
    calendar: clock.TradingCalendar = clock.BIST,
):
    """Yükselen bir trend üzerinde dalgalanan fiyatlar (stratejiler alıp satsın diye)."""
    days = calendar.trading_days(start, end)
    closes = [
        base + 0.05 * i + base * 0.15 * math.sin(2 * math.pi * i / period + phase)
        for i in range(len(days))
    ]
    opens = [closes[0], *closes[:-1]]
    return validate_bars(
        pd.DataFrame(
            {
                "date": pd.to_datetime(days),
                "open": opens,
                "high": [max(o, c) * 1.01 for o, c in zip(opens, closes, strict=True)],
                "low": [min(o, c) * 0.99 for o, c in zip(opens, closes, strict=True)],
                "close": closes,
                "volume": [1_000_000.0 + 1000 * i for i in range(len(days))],
            }
        )
    )


class FakeSource:
    """Bellekteki tablolardan veri veren sahte kaynak."""

    name = "sahte"
    market = Market.BIST

    def __init__(self, data: dict[str, pd.DataFrame] | None = None):
        self.data = data or {}
        self.calls: list[tuple[str, date | None]] = []
        self.fail: set[str] = set()

    def list_instruments(self) -> list[Instrument]:
        return [Instrument(symbol, symbol, Market.BIST) for symbol in sorted(self.data)]

    def fetch_bars(self, symbol: str, start: date | None = None) -> pd.DataFrame:
        from borsa_asistani.data.base import DataSourceError

        self.calls.append((symbol, start))
        if symbol in self.fail or symbol not in self.data:
            raise DataSourceError(f"{symbol} bulunamadı")
        bars = self.data[symbol]
        if start is not None:
            bars = bars[bars["date"] >= pd.Timestamp(start)]
        return bars.reset_index(drop=True)


class FakeBot:
    """Telegram API'si yerine gönderilen mesajları biriktirir."""

    def __init__(self, fail: bool = False):
        self.sent: list[dict] = []
        self.fail = fail

    async def send_message(self, chat_id, text, **kwargs):
        if self.fail:
            from telegram.error import NetworkError

            raise NetworkError("bağlantı yok")
        self.sent.append({"chat_id": chat_id, "text": text, **kwargs})

    async def send_document(self, chat_id, document, **kwargs):
        if self.fail:
            from telegram.error import NetworkError

            raise NetworkError("bağlantı yok")
        self.sent.append({"chat_id": chat_id, "document": document.read(), **kwargs})
