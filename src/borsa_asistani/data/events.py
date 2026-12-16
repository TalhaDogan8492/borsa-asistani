"""Şirket olayları: KAP bildirimleri (BIST) ve bilanço açıklamaları (BIST, ABD).

- BIST: son KAP bildirimleri `borsapy` ile (KAP'tan; hisse başına son ~20 bildirim),
  beklenen bilanço günleri de aynı kaynaktan.
- ABD: geçmiş ve beklenen bilanço günleri, hisse başına kâr (EPS) beklentisi ve
  gerçekleşeni `yfinance` ile.

Olaylar istendiğinde indirilir ve `<veri>/olaylar/<piyasa>/<KOD>.json` dosyasında
birikir; kaynak yalnızca son bildirimleri verdiği için kayıt zamanla geçmişe uzar.
Kayıt `MAX_AGE`'den yeniyse kaynağa gidilmez; kaynağa ulaşılamazsa kayıt kullanılır.
"""

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from borsa_asistani.core.clock import TradingCalendar
from borsa_asistani.core.logger import get_logger
from borsa_asistani.core.markets import Market, spec

log = get_logger(__name__)

#: Kayıt bundan eskiyse kaynaktan yenilenir
MAX_AGE = timedelta(hours=6)
#: Hisse başına saklanan en fazla olay
KEEP = 500

KAP = "kap"
EARNINGS = "bilanco"


@dataclass(frozen=True, slots=True)
class Event:
    #: Olayın zamanı (piyasanın yerel saati, saat dilimi bilgisiz)
    moment: datetime
    kind: str
    title: str
    url: str = ""

    @property
    def key(self) -> tuple:
        # Bilanço günü bir kez sayılır: beklenen kayıt, açıklanınca gerçekleşenle değişir
        if self.kind == EARNINGS:
            return (self.moment.date(), EARNINGS)
        return (self.moment, self.kind, self.title)


def session_of(moment: datetime, calendar: TradingCalendar) -> date:
    """Olayın fiyata yansıyacağı ilk işlem günü.

    Seans kapanışından sonra (veya tatilde) açıklanan olay bir sonraki işlem gününü etkiler.
    """
    day = moment.date()
    if calendar.is_trading_day(day) and moment.time() < calendar.session_close(day):
        return day
    day += timedelta(days=1)
    while not calendar.is_trading_day(day):
        day += timedelta(days=1)
    return day


def _fmt(value: float) -> str:
    return f"{value:.2f}".replace(".", ",")


def _signed(value: float) -> str:
    sign = "+" if value > 0 else "-" if value < 0 else ""
    return f"{sign}%{abs(value):.1f}".replace(".", ",")


def kap_events(symbol: str, client: Any = None) -> list[Event]:
    """Son KAP bildirimleri ve beklenen bilanço günleri (BIST)."""
    if client is None:
        import borsapy as client
    ticker = client.Ticker(symbol)
    events = []
    news = ticker.news
    if news is not None and not news.empty:
        for row in news.itertuples(index=False):
            try:
                moment = datetime.strptime(str(row.Date), "%d.%m.%Y %H:%M:%S")
            except ValueError:
                continue
            title = str(row.Title).strip()
            kind = EARNINGS if "finansal rapor" in title.casefold() else KAP
            events.append(Event(moment, kind, title, str(row.URL)))
    try:
        upcoming = ticker.earnings_dates
    except Exception as exc:  # bilanço takvimi olmayan hisseler
        log.debug("%s bilanço takvimi alınamadı: %s", symbol, exc)
        upcoming = None
    if upcoming is not None and not upcoming.empty:
        today = pd.Timestamp.now().normalize()
        for day in upcoming.index:
            stamp = pd.Timestamp(day)
            if stamp.tz is not None:
                stamp = stamp.tz_localize(None)
            if stamp >= today:
                # saat bilinmiyor; KAP'ta bilançolar çoğunlukla seans sonrası açıklanır
                moment = stamp.normalize() + pd.Timedelta(hours=18, minutes=30)
                events.append(Event(moment.to_pydatetime(), EARNINGS, "Bilanço (beklenen)"))
    return events


def us_events(symbol: str, client: Any = None) -> list[Event]:
    """Geçmiş ve beklenen bilanço açıklamaları (ABD)."""
    if client is None:
        import yfinance as client
    table = client.Ticker(symbol).get_earnings_dates(limit=16)
    if table is None or table.empty:
        return []
    tz = spec(Market.US).calendar.tz
    events = []
    for stamp, row in table.iterrows():
        moment = pd.Timestamp(stamp)
        if moment.tz is not None:
            moment = moment.tz_convert(tz).tz_localize(None)
        estimate = row.get("EPS Estimate")
        reported = row.get("Reported EPS")
        surprise = row.get("Surprise(%)")
        if pd.notna(reported):
            title = f"Bilanço: hisse başı kâr {_fmt(reported)}"
            if pd.notna(estimate):
                title += f" (beklenti {_fmt(estimate)}"
                title += f", sürpriz {_signed(surprise)})" if pd.notna(surprise) else ")"
        elif pd.notna(estimate):
            title = f"Bilanço (beklenen; kâr beklentisi {_fmt(estimate)})"
        else:
            title = "Bilanço (beklenen)"
        events.append(Event(moment.to_pydatetime(), EARNINGS, title))
    return events


FETCHERS: dict[Market, Callable[[str], list[Event]]] = {
    Market.BIST: kap_events,
    Market.US: us_events,
}


def _path(data_dir: Path, market: Market, symbol: str) -> Path:
    return Path(data_dir) / "olaylar" / str(market) / f"{symbol}.json"


def _read(file: Path) -> tuple[datetime | None, list[Event]]:
    if not file.exists():
        return None, []
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
        fetched = datetime.fromisoformat(data["fetched"])
        events = [
            Event(datetime.fromisoformat(e["moment"]), e["kind"], e["title"], e.get("url", ""))
            for e in data["events"]
        ]
    except (OSError, ValueError, KeyError, TypeError):
        log.warning("%s okunamadı; yeniden indirilecek", file.name)
        return None, []
    return fetched, events


def _write(file: Path, fetched: datetime, events: list[Event]) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "fetched": fetched.isoformat(timespec="seconds"),
        "events": [
            {"moment": e.moment.isoformat(), "kind": e.kind, "title": e.title, "url": e.url}
            for e in events
        ],
    }
    tmp = file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    os.replace(tmp, file)


def merge_events(old: list[Event], new: list[Event]) -> list[Event]:
    """Eski ve yeni olayları birleştirir (aynı olayda yenisi geçerli), zamana göre sıralar."""
    merged = {e.key: e for e in old}
    merged.update({e.key: e for e in new})
    return sorted(merged.values(), key=lambda e: e.moment)[-KEEP:]


def get_events(
    data_dir: Path,
    market: Market,
    symbol: str,
    fetch: Callable[[str], list[Event]] | None = None,
    now: Callable[[], datetime] = datetime.now,
    max_age: timedelta = MAX_AGE,
) -> list[Event]:
    """Hissenin olayları (zamana göre sıralı). Kayıt eskiyse kaynaktan yenilenir."""
    file = _path(data_dir, market, symbol)
    fetched, stored = _read(file)
    current = now()
    if fetched is not None and current - fetched < max_age:
        return stored
    fetch = fetch or FETCHERS.get(market)
    if fetch is None:
        return stored
    try:
        fresh = fetch(symbol)
    except Exception as exc:
        log.warning("%s olayları alınamadı: %s", symbol, exc)
        return stored
    events = merge_events(stored, fresh)
    _write(file, current, events)
    return events
