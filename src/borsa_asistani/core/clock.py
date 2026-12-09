"""Borsa İstanbul saati ve seans bilgisi.

Sunucu hangi saat diliminde çalışırsa çalışsın, tüm zaman hesapları İstanbul
saatiyle yapılır. Saat dilimi bilgisi olmayan (naive) zamanlar kabul edilmez;
bunlar sessizce yanlış sonuç verebilir.

Not: Resmî tatiller ve yarım günler henüz hesaba katılmıyor (Faz 1'de eklenecek);
şimdilik yalnızca hafta sonu kapalı sayılır.
"""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

BIST_TZ = ZoneInfo("Europe/Istanbul")

#: Sürekli işlem seansının başlangıcı
SESSION_OPEN = time(10, 0)
#: Kapanış seansı dahil günün bitişi
SESSION_CLOSE = time(18, 10)


def now() -> datetime:
    """Şu anki İstanbul saati (saat dilimi bilgisiyle)."""
    return datetime.now(BIST_TZ)


def today() -> date:
    """İstanbul'a göre bugünün tarihi."""
    return now().date()


def to_istanbul(moment: datetime) -> datetime:
    """Saat dilimi bilgisi olan bir zamanı İstanbul saatine çevirir."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("Saat dilimi bilgisi olmayan zaman kabul edilmez")
    return moment.astimezone(BIST_TZ)


def is_trading_day(day: date) -> bool:
    """O gün işlem günü mü? (Şimdilik yalnızca hafta içi kontrolü.)"""
    return day.weekday() < 5


def is_session_open(moment: datetime | None = None) -> bool:
    """Verilen anda (varsayılan: şimdi) borsa seansı açık mı?"""
    local = now() if moment is None else to_istanbul(moment)
    return is_trading_day(local.date()) and SESSION_OPEN <= local.time() < SESSION_CLOSE
