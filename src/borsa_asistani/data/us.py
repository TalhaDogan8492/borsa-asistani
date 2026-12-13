"""ABD adaptörü: NYSE/NASDAQ hisse fiyatları (yfinance) ve S&P 500 listesi.

Fiyatlar Yahoo Finance'ten `yfinance` ile alınır; ücretsizdir ve günlük çalışma
için yeterlidir. Kaynak `DataSource` arayüzünün arkasındadır; ileride ücretli
veya gerçek zamanlı bir sağlayıcıyla değiştirilebilir.

Önemli kararlar (BIST adaptörüyle aynı):
- **Yalnızca bölünme düzeltmeli fiyat** kullanılır (`auto_adjust=False`; Yahoo'nun
  "Close" sütunu bölünmeye göre düzeltilmiştir, temettüye göre değil). Kıyaslama
  serisi (SPY) de aynı şekilde temettüsüz alınır; karşılaştırma adil kalır.
- **Kesinleşmemiş mum atılır** (bkz. `clock.NYSE.last_completed_session`).
- **Geçmiş `HISTORY_START`'tan başlar.** Yahoo bazı hisselerde 1960'lara kadar
  iner; o kadar eski veri bugünkü S&P 500 listesiyle anlamlı değildir.
- Yahoo bazen işlem olmayan günler için boş satır döndürür; bunlar atılır.
- Yahoo'da açılış/kapanış nadiren gün aralığının biraz dışında kalır; küçük farklar
  onarılıp loglanır (bkz. `_repair_range`), büyükleri bozuk veri sayılır.

Hisse listesi Wikipedia'daki "List of S&P 500 companies" tablosundan okunur;
GICS sektörleri ve hissenin endekse giriş günü de oradan gelir. Hisse kodları
Yahoo biçimindedir (BRK.B → BRK-B).
"""

import time
import urllib.request
from collections.abc import Callable
from datetime import date, datetime
from html.parser import HTMLParser
from typing import Any

import pandas as pd

from borsa_asistani.core import clock
from borsa_asistani.core.logger import get_logger
from borsa_asistani.data.base import DataSourceError
from borsa_asistani.data.models import (
    PRICE_COLUMNS,
    Instrument,
    Market,
    empty_bars,
    validate_bars,
)

log = get_logger(__name__)

SP500_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
USER_AGENT = "borsa-asistani/0.1 (kisisel kullanim)"
#: Bundan eski fiyatlar indirilmez
HISTORY_START = date(2000, 1, 1)
#: Açılış/kapanış gün aralığının en fazla bu oranda dışındaysa onarılır (bkz. `_repair_range`)
RANGE_REPAIR_LIMIT = 0.02
CURRENCY = "USD"

_COLUMN_MAP = {"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"}


class _ConstituentsParser(HTMLParser):
    """`id="constituents"` tablosunun hücre metinlerini satır satır toplar."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._depth = 0  # hedef tablonun içindeyken iç içe tablo derinliği
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            if self._depth:
                self._depth += 1
            elif dict(attrs).get("id") == "constituents":
                self._depth = 1
        elif self._depth == 1 and tag == "tr":
            self._row = []
        elif self._depth == 1 and tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if not self._depth:
            return
        if tag == "table":
            self._depth -= 1
        elif tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


def parse_sp500(html: str) -> list[Instrument]:
    """Wikipedia sayfasından S&P 500 hisseleri (kod, ad, GICS sektörü)."""
    parser = _ConstituentsParser()
    parser.feed(html)
    if not parser.rows:
        raise DataSourceError("S&P 500 tablosu sayfada bulunamadı")
    header, *rows = parser.rows
    try:
        symbol_col = header.index("Symbol")
        name_col = header.index("Security")
        sector_col = next(i for i, h in enumerate(header) if h.endswith("Sector"))
    except (ValueError, StopIteration):
        raise DataSourceError(
            f"S&P 500 tablosunun sütunları beklenenden farklı: {header}"
        ) from None
    added_col = header.index("Date added") if "Date added" in header else len(header)
    instruments = []
    for row in rows:
        if len(row) <= max(symbol_col, name_col, sector_col):
            continue
        symbol = row[symbol_col].strip().upper().replace(".", "-")
        if symbol:
            instruments.append(
                Instrument(
                    symbol=symbol,
                    name=row[name_col].strip(),
                    market=Market.US,
                    currency=CURRENCY,
                    sector=row[sector_col].strip(),
                    added=_parse_day(row[added_col]) if added_col < len(row) else None,
                )
            )
    if len(instruments) < 400:
        raise DataSourceError(f"S&P 500 listesi eksik geldi ({len(instruments)} hisse)")
    return instruments


def _parse_day(text: str) -> date | None:
    try:
        return date.fromisoformat(text.strip()[:10])
    except ValueError:
        return None


def download_page(url: str, timeout: float = 30.0) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8")


class UsSource:
    """ABD hisseleri için veri kaynağı."""

    name = "yfinance"
    market = Market.US

    def __init__(
        self,
        universe: str = "SP500",
        client: Any = None,
        min_interval: float = 0.5,
        now: Callable[[], datetime] = clock.NYSE.now,
        market: Market = Market.US,
        fetch_page: Callable[[str], str] = download_page,
        history_start: date = HISTORY_START,
    ):
        """
        Args:
            universe: Takip edilecek hisseler; şimdilik yalnızca "SP500".
            client: yfinance modülü. Testlerde sahtesi verilir; verilmezse gerçeği yüklenir.
            min_interval: İki istek arasındaki en kısa süre (saniye).
            now: Şu anki zamanı veren fonksiyon (testlerde sabitlenir).
            market: Verinin depoda hangi pazar altında tutulacağı. Kıyaslama (SPY)
                aynı kaynaktan `Market.INDEX` ile çekilir.
            fetch_page: Hisse listesinin sayfasını indiren fonksiyon (testlerde sahte).
            history_start: Tüm geçmiş istendiğinde başlanacak gün.
        """
        if universe != "SP500":
            raise ValueError(f"Desteklenmeyen ABD evreni: {universe} (yalnızca SP500)")
        self.universe = universe
        self.market = market
        self._client = client
        self.min_interval = min_interval
        self._now = now
        self._fetch_page = fetch_page
        self.history_start = history_start
        self._last_request = 0.0
        self._instruments: list[Instrument] | None = None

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
        """S&P 500 hisseleri (sektörleriyle)."""
        if self._instruments is None:
            try:
                page = self._fetch_page(SP500_URL)
            except Exception as exc:
                raise DataSourceError(f"S&P 500 listesi alınamadı: {exc}") from exc
            self._instruments = parse_sp500(page)
        return list(self._instruments)

    def fetch_sector(self, symbol: str) -> str | None:
        """Hissenin GICS sektörü (S&P 500 listesinden); listede yoksa None."""
        sectors = {i.symbol: i.sector for i in self.list_instruments()}
        return sectors.get(symbol) or None

    def fetch_bars(self, symbol: str, start: date | None = None) -> pd.DataFrame:
        """`start` gününden (verilmezse `history_start`'tan) bugüne kesinleşmiş günlük fiyatlar."""
        self._throttle()
        try:
            raw = self.client.Ticker(symbol).history(
                start=(start or self.history_start).isoformat(),
                interval="1d",
                auto_adjust=False,
                actions=False,
            )
        except Exception as exc:
            raise DataSourceError(f"{symbol} fiyatları alınamadı: {exc}") from exc

        bars = self._normalize(raw)
        cutoff = pd.Timestamp(clock.NYSE.last_completed_session(self._now()))
        dropped = int((bars["date"] > cutoff).sum())
        if dropped:
            log.debug("%s: kesinleşmemiş %d mum atıldı", symbol, dropped)
        bars = bars[bars["date"] <= cutoff]
        if start is not None:
            bars = bars[bars["date"] >= pd.Timestamp(start)]
        return bars.reset_index(drop=True)

    @staticmethod
    def _normalize(raw: pd.DataFrame | None) -> pd.DataFrame:
        if raw is None or raw.empty:
            return empty_bars()
        frame = raw.rename(columns=_COLUMN_MAP)
        missing = [c for c in _COLUMN_MAP.values() if c not in frame.columns]
        if missing:
            raise DataSourceError(f"Beklenen sütunlar yok: {missing}")
        index = pd.DatetimeIndex(raw.index)
        if index.tz is not None:
            index = index.tz_convert(clock.NYSE_TZ).tz_localize(None)
        frame = frame.assign(date=index.normalize()).reset_index(drop=True)
        empty = frame[PRICE_COLUMNS].isna().any(axis=1)
        if empty.any():
            log.debug("Fiyatı olmayan %d satır atıldı", int(empty.sum()))
            frame = frame[~empty]
        frame = frame.assign(volume=frame["volume"].fillna(0.0))
        return validate_bars(_repair_range(frame))


def _repair_range(frame: pd.DataFrame) -> pd.DataFrame:
    """Yahoo'da açılış/kapanışın gün aralığının biraz dışında kaldığı mumları düzeltir.

    Ör. HUBB 2021-05-05: açılış 195,98 ama en düşük 196,21. Fark `RANGE_REPAIR_LIMIT`'i
    geçmiyorsa aralık açılış ve kapanışı kapsayacak kadar genişletilir ve uyarı
    loglanır; daha büyük tutarsızlık bozuk veridir ve `validate_bars` reddeder.
    """
    top = frame[["open", "close"]].max(axis=1)
    bottom = frame[["open", "close"]].min(axis=1)
    above = frame["high"] < top
    below = frame["low"] > bottom
    small = (top / frame["high"] - 1 <= RANGE_REPAIR_LIMIT) & (
        1 - bottom / frame["low"] <= RANGE_REPAIR_LIMIT
    )
    fix = (above | below) & small
    if not fix.any():
        return frame
    days = [d.date().isoformat() for d in frame.loc[fix, "date"]]
    log.warning("Yahoo verisinde aralık dışı açılış/kapanış düzeltildi: %s", ", ".join(days[:5]))
    frame = frame.copy()
    frame.loc[fix, "high"] = frame.loc[fix, ["high", "open", "close"]].max(axis=1)
    frame.loc[fix, "low"] = frame.loc[fix, ["low", "open", "close"]].min(axis=1)
    return frame
