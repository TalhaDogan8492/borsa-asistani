"""Veri kalitesi kontrolleri.

`validate_bars` bozuk veriyi (eksik değer, negatif fiyat...) zaten reddeder.
Buradaki kontroller ise geçerli görünen ama şüpheli durumları bulur:
eksik işlem günleri, tatilde gelen veri, hacimsiz günler, olağandışı
sıçramalar, uzun süre değişmeyen fiyat ve güncel olmayan veri.

Bunlar her zaman hata değildir (ör. işlem yasağı getirilen bir hissede günler
eksik olabilir); bu yüzden çoğu "uyarı" düzeyindedir.
"""

from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

import pandas as pd

from borsa_asistani.core import clock

#: BIST'te günlük fiyat limiti ±%10'dur (ABD'de limit yok). Ardışık iki gün arasında
#: bundan büyük bir fark, işlem durdurması sonrası boşluk, düzeltilmemiş bölünme ya da
#: (ABD'de) bilanço gibi gerçek bir haber olabilir.
JUMP_THRESHOLD = 0.20
#: Kapanışın bu kadar işlem günü üst üste aynı kalması şüphelidir
FLAT_DAYS = 5


class Severity(StrEnum):
    WARNING = "uyarı"
    ERROR = "hata"


@dataclass(frozen=True, slots=True)
class Issue:
    kind: str
    severity: Severity
    message: str
    dates: tuple[date, ...] = field(default=())


def _dates(series: pd.Series) -> tuple[date, ...]:
    return tuple(timestamp.date() for timestamp in series)


def check_bars(
    bars: pd.DataFrame,
    expected_last: date | None = None,
    calendar: clock.TradingCalendar = clock.BIST,
) -> list[Issue]:
    """Standart biçimdeki fiyat tablosunu denetler, bulunan sorunları döndürür.

    Args:
        bars: `validate_bars`'tan geçmiş fiyat tablosu.
        expected_last: Verinin ulaşması gereken son gün (genellikle
            `calendar.last_completed_session()`); verilirse güncellik de denetlenir.
        calendar: Hissenin piyasasının takvimi (eksik gün ve tatil denetimi için).
    """
    if bars.empty:
        return [Issue("bos", Severity.ERROR, "Kayıtlı veri yok")]

    issues: list[Issue] = []
    dates = bars["date"]
    first, last = dates.iloc[0].date(), dates.iloc[-1].date()
    present = set(_dates(dates))

    missing = [day for day in calendar.trading_days(first, last) if day not in present]
    if missing:
        issues.append(
            Issue(
                "eksik_gun",
                Severity.WARNING,
                f"{len(missing)} işlem günü eksik (işlem yasağı olabilir)",
                tuple(missing),
            )
        )

    closed = [day for day in sorted(present) if not calendar.is_trading_day(day)]
    if closed:
        issues.append(
            Issue(
                "tatil_verisi",
                Severity.WARNING,
                f"{len(closed)} gün borsa kapalıyken veri var (takvim hatası olabilir)",
                tuple(closed),
            )
        )

    zero_volume = bars[bars["volume"] == 0]
    if not zero_volume.empty:
        issues.append(
            Issue(
                "sifir_hacim",
                Severity.WARNING,
                f"{len(zero_volume)} gün işlem hacmi sıfır",
                _dates(zero_volume["date"]),
            )
        )

    change = bars["close"].pct_change().abs()
    jumps = bars[change > JUMP_THRESHOLD]
    if not jumps.empty:
        issues.append(
            Issue(
                "sicrama",
                Severity.WARNING,
                f"{len(jumps)} günde kapanış önceki güne göre %{JUMP_THRESHOLD * 100:.0f}'den "
                "fazla değişmiş (düzeltilmemiş bölünme olabilir)",
                _dates(jumps["date"]),
            )
        )

    # Kapanışın değiştiği her yerde yeni bir "seri" başlar; uzun seriler şüpheli
    runs = (bars["close"] != bars["close"].shift()).cumsum()
    run_lengths = runs.map(runs.value_counts())
    flat = bars[run_lengths >= FLAT_DAYS]
    if not flat.empty:
        issues.append(
            Issue(
                "sabit_fiyat",
                Severity.WARNING,
                f"Kapanış en az {FLAT_DAYS} işlem günü üst üste değişmemiş",
                _dates(flat["date"]),
            )
        )

    if expected_last is not None and last < expected_last:
        behind = len(calendar.trading_days(last, expected_last)) - 1
        issues.append(
            Issue(
                "guncel_degil",
                Severity.WARNING,
                f"Veri güncel değil: son gün {last}, beklenen {expected_last} "
                f"({behind} işlem günü geride)",
            )
        )

    return issues
