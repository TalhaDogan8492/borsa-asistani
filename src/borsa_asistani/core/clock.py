"""Borsa İstanbul saati, tatil takvimi ve seans bilgisi.

Sunucu hangi saat diliminde çalışırsa çalışsın, tüm zaman hesapları İstanbul
saatiyle yapılır. Saat dilimi bilgisi olmayan (naive) zamanlar kabul edilmez;
bunlar sessizce yanlış sonuç verebilir.

Tatiller `holidays` paketinin Borsa İstanbul (XIST) takviminden gelir. Dini
bayramlar ay takvimine göre hesaplandığı için ileriki yıllarda resmî ilanla
bir gün kayabilir.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import holidays

BIST_TZ = ZoneInfo("Europe/Istanbul")

#: Sürekli işlem seansının başlangıcı
SESSION_OPEN = time(10, 0)
#: Kapanış seansı dahil günün bitişi
SESSION_CLOSE = time(18, 10)
#: Arife (yarım gün): sürekli işlem 12:30'da, kapanış seansı 12:40'ta biter
HALF_DAY_CLOSE = time(12, 40)
#: Kaynaktaki ~15 dk gecikme + pay: seans bittikten bu kadar sonra günlük mum kesinleşmiş sayılır
SETTLE_DELAY = timedelta(minutes=30)

_HOLIDAYS = holidays.financial_holidays("XIST", categories=("public",))
_HALF_DAYS = holidays.financial_holidays("XIST", categories=("half_day",))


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


def holiday_name(day: date) -> str | None:
    """O gün borsa tatiliyse tatilin adı, değilse None."""
    return _HOLIDAYS.get(day)


def is_trading_day(day: date) -> bool:
    """O gün borsada işlem var mı? (Hafta sonu ve resmî tatiller hariç.)"""
    return day.weekday() < 5 and day not in _HOLIDAYS


def is_half_day(day: date) -> bool:
    """Arife gibi öğleden sonra kapalı olan işlem günü mü?"""
    return is_trading_day(day) and day in _HALF_DAYS


def session_close(day: date) -> time:
    """O günün kapanış saati (yarım günlerde erken)."""
    return HALF_DAY_CLOSE if is_half_day(day) else SESSION_CLOSE


def is_session_open(moment: datetime | None = None) -> bool:
    """Verilen anda (varsayılan: şimdi) borsa seansı açık mı?"""
    local = now() if moment is None else to_istanbul(moment)
    day = local.date()
    return is_trading_day(day) and SESSION_OPEN <= local.time() < session_close(day)


def previous_trading_day(day: date) -> date:
    """`day`'den önceki son işlem günü."""
    day -= timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day


def last_completed_session(moment: datetime | None = None) -> date:
    """Günlük mumu kesinleşmiş en son işlem günü.

    Seans sürerken (veya bittikten hemen sonra) bugünün mumu henüz kesin değildir;
    bu durumda bir önceki işlem günü döner.
    """
    local = now() if moment is None else to_istanbul(moment)
    day = local.date()
    if is_trading_day(day):
        settled = datetime.combine(day, session_close(day), tzinfo=BIST_TZ) + SETTLE_DELAY
        if local >= settled:
            return day
    return previous_trading_day(day)


def trading_days(start: date, end: date) -> list[date]:
    """`start` ile `end` arasındaki (ikisi dahil) işlem günleri."""
    days = []
    day = start
    while day <= end:
        if is_trading_day(day):
            days.append(day)
        day += timedelta(days=1)
    return days
