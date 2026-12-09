"""Fiyat güncelleyici: kaynaktan indirir, depoya kaldığı yerden ekler.

Her hisse için:
1. Depoda hiç kayıt yoksa tüm geçmiş indirilir.
2. Kayıt varsa, son kayıtlı günden birkaç gün GERİDEN başlayarak indirilir.
   Bu örtüşen günler karşılaştırılır: kaynak geçmişi yeniden düzeltmişse
   (bölünme, bedelsiz) fiyatlar tutmaz ve o hissenin tüm geçmişi baştan indirilir.
3. Bir hissedeki hata diğerlerini durdurmaz; sonuç listesinde raporlanır.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum

import pandas as pd

from borsa_asistani.core.logger import get_logger
from borsa_asistani.data.base import DataSource, DataSourceError
from borsa_asistani.data.models import BarValidationError
from borsa_asistani.storage.bars import BarStore

log = get_logger(__name__)

#: Son kayıttan kaç takvim günü geriden indirmeye başlanacağı (düzeltme kontrolü için)
OVERLAP_DAYS = 10
#: Örtüşen günlerde kapanış fiyatları arasında kabul edilen en büyük göreli fark
ADJUSTMENT_TOLERANCE = 0.005


class UpdateStatus(StrEnum):
    NEW = "yeni"  # ilk kez indirildi
    UPDATED = "güncellendi"  # yeni günler eklendi
    UNCHANGED = "değişmedi"  # eklenecek gün yok
    REFETCHED = "yeniden indirildi"  # geçmiş düzeltildiği için baştan indirildi
    FAILED = "hata"


@dataclass(frozen=True, slots=True)
class UpdateResult:
    symbol: str
    status: UpdateStatus
    added: int = 0
    total: int = 0
    last: date | None = None
    error: str | None = None


def _history_changed(stored: pd.DataFrame, fresh: pd.DataFrame) -> bool:
    """Örtüşen günlerde kaynaktaki kapanışlar kayıttakinden belirgin farklı mı?"""
    merged = stored.merge(fresh, on="date", suffixes=("_old", "_new"))
    if merged.empty:
        return False
    diff = (merged["close_new"] / merged["close_old"] - 1).abs()
    return bool((diff > ADJUSTMENT_TOLERANCE).any())


def update_symbol(
    source: DataSource, store: BarStore, symbol: str, full: bool = False
) -> UpdateResult:
    """Tek bir hissenin verisini günceller. Hata durumunda istisna fırlatmaz."""
    market = source.market
    try:
        stored = store.read(market, symbol)
        if full or stored.empty:
            bars = source.fetch_bars(symbol)
            if bars.empty:
                return UpdateResult(symbol, UpdateStatus.FAILED, error="Kaynakta veri yok")
            total = store.write(market, symbol, bars, replace=True)
            status = UpdateStatus.REFETCHED if not stored.empty else UpdateStatus.NEW
            return UpdateResult(
                symbol, status, added=total, total=total, last=bars["date"].iloc[-1].date()
            )

        last = stored["date"].iloc[-1].date()
        fresh = source.fetch_bars(symbol, start=last - timedelta(days=OVERLAP_DAYS))

        if _history_changed(stored, fresh):
            log.info("%s: kaynak geçmişi düzeltmiş, tüm geçmiş yeniden indiriliyor", symbol)
            bars = source.fetch_bars(symbol)
            total = store.write(market, symbol, bars, replace=True)
            return UpdateResult(
                symbol,
                UpdateStatus.REFETCHED,
                added=total - len(stored),
                total=total,
                last=bars["date"].iloc[-1].date(),
            )

        new_rows = fresh[fresh["date"] > pd.Timestamp(last)]
        if new_rows.empty:
            return UpdateResult(symbol, UpdateStatus.UNCHANGED, total=len(stored), last=last)

        total = store.write(market, symbol, fresh)
        return UpdateResult(
            symbol,
            UpdateStatus.UPDATED,
            added=len(new_rows),
            total=total,
            last=new_rows["date"].iloc[-1].date(),
        )
    except (DataSourceError, BarValidationError) as exc:
        log.warning("%s güncellenemedi: %s", symbol, exc)
        return UpdateResult(symbol, UpdateStatus.FAILED, error=str(exc))


def update_many(
    source: DataSource,
    store: BarStore,
    symbols: Iterable[str],
    full: bool = False,
    on_result: Callable[[UpdateResult], None] | None = None,
) -> list[UpdateResult]:
    """Birden çok hisseyi sırayla günceller; her sonuç için `on_result` çağrılır."""
    results = []
    for symbol in symbols:
        result = update_symbol(source, store, symbol, full=full)
        results.append(result)
        if on_result is not None:
            on_result(result)
    return results
