"""Borsa saatleri, tatil takvimleri ve seans bilgisi.

Her piyasanın kendi takvimi vardır (`TradingCalendar`): saat dilimi, seans
saatleri, tatiller ve yarım günler. Sunucu hangi saat diliminde çalışırsa
çalışsın hesaplar o piyasanın yerel saatiyle yapılır. Saat dilimi bilgisi
olmayan (naive) zamanlar kabul edilmez; bunlar sessizce yanlış sonuç verebilir.

- `BIST`: Borsa İstanbul (İstanbul saati)
- `NYSE`: ABD borsaları, NYSE ve NASDAQ aynı takvimi izler (New York saati)

Modül düzeyindeki fonksiyonlar (`now`, `is_trading_day`, `last_completed_session`...)
Borsa İstanbul içindir. Tatiller `holidays` paketinden gelir; BIST'te dini
bayramlar ay takvimine göre hesaplandığı için ileriki yıllarda resmî ilanla bir
gün kayabilir.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import holidays

BIST_TZ = ZoneInfo("Europe/Istanbul")
NYSE_TZ = ZoneInfo("America/New_York")

#: Sürekli işlem seansının başlangıcı
SESSION_OPEN = time(10, 0)
#: Kapanış seansı dahil günün bitişi
SESSION_CLOSE = time(18, 10)
#: Arife (yarım gün): sürekli işlem 12:30'da, kapanış seansı 12:40'ta biter
HALF_DAY_CLOSE = time(12, 40)
#: Kaynaktaki ~15 dk gecikme + pay: seans bittikten bu kadar sonra günlük mum kesinleşmiş sayılır
SETTLE_DELAY = timedelta(minutes=30)


class TradingCalendar:
    """Bir piyasanın işlem günleri ve seans saatleri."""

    def __init__(
        self,
        code: str,
        tz: ZoneInfo,
        session_open: time,
        session_close: time,
        half_day_close: time,
        settle_delay: timedelta,
        closed_days: holidays.HolidayBase,
        half_days: holidays.HolidayBase,
    ):
        """
        Args:
            code: Takvimin kısa adı (XIST, NYSE).
            tz: Piyasanın saat dilimi; günler bu saate göre belirlenir.
            session_open: Sürekli işlemin başlangıcı.
            session_close: Kapanış (kapanış seansı dahil).
            half_day_close: Yarım günlerde kapanış.
            settle_delay: Kapanıştan bu kadar sonra günlük mum kesinleşmiş sayılır
                (kaynaktaki gecikme + pay).
            closed_days: Piyasanın kapalı olduğu (tatil) günler.
            half_days: Erken kapanan günler.
        """
        self.code = code
        self.tz = tz
        self.session_open = session_open
        self.close_time = session_close
        self.half_day_close = half_day_close
        self.settle_delay = settle_delay
        self._holidays = closed_days
        self._half_days = half_days

    def __repr__(self) -> str:
        return f"TradingCalendar({self.code})"

    def now(self) -> datetime:
        """Piyasanın yerel saatiyle şu an."""
        return datetime.now(self.tz)

    def today(self) -> date:
        """Piyasanın yerel saatine göre bugünün tarihi."""
        return self.now().date()

    def to_local(self, moment: datetime) -> datetime:
        """Saat dilimi bilgisi olan bir zamanı piyasanın yerel saatine çevirir."""
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise ValueError("Saat dilimi bilgisi olmayan zaman kabul edilmez")
        return moment.astimezone(self.tz)

    def holiday_name(self, day: date) -> str | None:
        """O gün borsa tatiliyse tatilin adı, değilse None."""
        return self._holidays.get(day)

    def is_trading_day(self, day: date) -> bool:
        """O gün borsada işlem var mı? (Hafta sonu ve resmî tatiller hariç.)"""
        return day.weekday() < 5 and day not in self._holidays

    def is_half_day(self, day: date) -> bool:
        """Öğleden sonra kapalı olan işlem günü mü?"""
        return self.is_trading_day(day) and day in self._half_days

    def session_close(self, day: date) -> time:
        """O günün kapanış saati (yarım günlerde erken)."""
        return self.half_day_close if self.is_half_day(day) else self.close_time

    def is_session_open(self, moment: datetime | None = None) -> bool:
        """Verilen anda (varsayılan: şimdi) seans açık mı?"""
        local = self.now() if moment is None else self.to_local(moment)
        day = local.date()
        return self.is_trading_day(day) and self.session_open <= local.time() < self.session_close(
            day
        )

    def previous_trading_day(self, day: date) -> date:
        """`day`'den önceki son işlem günü."""
        day -= timedelta(days=1)
        while not self.is_trading_day(day):
            day -= timedelta(days=1)
        return day

    def last_completed_session(self, moment: datetime | None = None) -> date:
        """Günlük mumu kesinleşmiş en son işlem günü.

        Seans sürerken (veya bittikten hemen sonra) bugünün mumu henüz kesin değildir;
        bu durumda bir önceki işlem günü döner.
        """
        local = self.now() if moment is None else self.to_local(moment)
        day = local.date()
        if self.is_trading_day(day):
            close = datetime.combine(day, self.session_close(day), tzinfo=self.tz)
            if local >= close + self.settle_delay:
                return day
        return self.previous_trading_day(day)

    def last_opened_session(self, moment: datetime | None = None) -> date:
        """Açılışı geçmiş en son işlem günü (o günün seansı sürüyor olabilir).

        Bu andan sonra verilen bir emir en erken bunu izleyen işlem gününün
        açılışında gerçekleşebilir.
        """
        local = self.now() if moment is None else self.to_local(moment)
        day = local.date()
        if self.is_trading_day(day) and local.time() >= self.session_open:
            return day
        return self.previous_trading_day(day)

    def trading_days(self, start: date, end: date) -> list[date]:
        """`start` ile `end` arasındaki (ikisi dahil) işlem günleri."""
        days = []
        day = start
        while day <= end:
            if self.is_trading_day(day):
                days.append(day)
            day += timedelta(days=1)
        return days


BIST = TradingCalendar(
    code="XIST",
    tz=BIST_TZ,
    session_open=SESSION_OPEN,
    session_close=SESSION_CLOSE,
    half_day_close=HALF_DAY_CLOSE,
    settle_delay=SETTLE_DELAY,
    closed_days=holidays.financial_holidays("XIST", categories=("public",)),
    half_days=holidays.financial_holidays("XIST", categories=("half_day",)),
)

#: NYSE/NASDAQ: 09:30–16:00 New York saati; bayram arifelerinde 13:00'te kapanır.
#: Günlük mum kapanış müzayedesinden sonra kesinleşir; kaynağa pay olarak 1 saat bırakılır.
NYSE = TradingCalendar(
    code="NYSE",
    tz=NYSE_TZ,
    session_open=time(9, 30),
    session_close=time(16, 0),
    half_day_close=time(13, 0),
    settle_delay=timedelta(hours=1),
    closed_days=holidays.financial_holidays("NYSE", categories=("public",)),
    half_days=holidays.financial_holidays("NYSE", categories=("half_day",)),
)


# --- Borsa İstanbul kısayolları ------------------------------------------------------


def now() -> datetime:
    """Şu anki İstanbul saati (saat dilimi bilgisiyle)."""
    return BIST.now()


def today() -> date:
    """İstanbul'a göre bugünün tarihi."""
    return BIST.today()


def to_istanbul(moment: datetime) -> datetime:
    """Saat dilimi bilgisi olan bir zamanı İstanbul saatine çevirir."""
    return BIST.to_local(moment)


def holiday_name(day: date) -> str | None:
    """O gün Borsa İstanbul tatiliyse tatilin adı, değilse None."""
    return BIST.holiday_name(day)


def is_trading_day(day: date) -> bool:
    """O gün Borsa İstanbul'da işlem var mı?"""
    return BIST.is_trading_day(day)


def is_half_day(day: date) -> bool:
    """Arife gibi öğleden sonra kapalı olan işlem günü mü?"""
    return BIST.is_half_day(day)


def session_close(day: date) -> time:
    """O günün kapanış saati (yarım günlerde erken)."""
    return BIST.session_close(day)


def is_session_open(moment: datetime | None = None) -> bool:
    """Verilen anda (varsayılan: şimdi) Borsa İstanbul seansı açık mı?"""
    return BIST.is_session_open(moment)


def previous_trading_day(day: date) -> date:
    """`day`'den önceki son işlem günü (BIST)."""
    return BIST.previous_trading_day(day)


def last_completed_session(moment: datetime | None = None) -> date:
    """Günlük mumu kesinleşmiş en son BIST işlem günü."""
    return BIST.last_completed_session(moment)


def trading_days(start: date, end: date) -> list[date]:
    """`start` ile `end` arasındaki (ikisi dahil) BIST işlem günleri."""
    return BIST.trading_days(start, end)
