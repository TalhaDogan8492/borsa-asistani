"""Bot içindeki izleyici: hangi piyasaya ne zaman bakılacağına karar verir, son durumu tutar."""

from collections.abc import Callable
from datetime import date, datetime

from sqlalchemy.orm import Session

from borsa_asistani.core.clock import BIST
from borsa_asistani.core.config import Settings
from borsa_asistani.core.logger import get_logger
from borsa_asistani.core.markets import STOCK_MARKETS, Market, spec
from borsa_asistani.data.intraday import IntradaySource
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.watch.service import CheckResult, check, is_watch_time

log = get_logger(__name__)

#: Sorun art arda bu kadar kontrolde görülürse bildirilir (anlık kopukluklar bildirilmez)
PROBLEM_STREAK = 3


class Monitor:
    """Seansı açık piyasaları denetler; `last` her piyasanın son kontrolüdür."""

    def __init__(
        self,
        open_db: Callable[[], Session],
        store: BarStore,
        settings: Settings,
        source: IntradaySource | None = None,
        now: Callable[[], datetime] = BIST.now,
    ):
        self.open_db = open_db
        self.store = store
        self.settings = settings
        self.source = source or IntradaySource()
        self.now = now
        self.last: dict[Market, CheckResult] = {}
        #: Sorunu bildirilen (piyasa, gün): aynı gün yeniden bildirilmez
        self._reported: set[tuple[Market, date]] = set()
        self._streak: dict[Market, int] = {}

    def run(self) -> list[CheckResult]:
        """Seansı açık her piyasaya bir kez bakar (ağa çıkar; eşzamanlı)."""
        results = []
        for market in STOCK_MARKETS:
            now = self.now()
            if not is_watch_time(market, now):
                continue
            try:
                with self.open_db() as db:
                    result = check(db, self.store, self.settings, self.source, market, now)
            except Exception as exc:
                log.exception("%s: gün içi kontrol başarısız", market, extra={"alert": False})
                result = CheckResult(market, now, problem=f"{type(exc).__name__}: {exc}")
            if result.problem is None:
                self._streak[market] = 0
            else:
                self._streak[market] = self._streak.get(market, 0) + 1
                log.warning("%s: gün içi izleme: %s", market, result.problem)
            self.last[market] = result
            results.append(result)
        return results

    def _key(self, result: CheckResult) -> tuple[Market, date]:
        return result.market, spec(result.market).calendar.to_local(result.at).date()

    def should_report(self, result: CheckResult) -> bool:
        """Sorun sürüyor ve bugün henüz bildirilmedi mi?"""
        return (
            result.problem is not None
            and self._streak.get(result.market, 0) >= PROBLEM_STREAK
            and self._key(result) not in self._reported
        )

    def mark_reported(self, result: CheckResult) -> None:
        self._reported.add(self._key(result))
