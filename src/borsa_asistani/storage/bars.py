"""Fiyat verisinin diskteki deposu.

Her enstrüman tek bir Parquet dosyasında durur:

    <data_dir>/bars/BIST/THYAO.parquet

Parquet sütun bazlı, sıkıştırılmış bir dosya biçimidir: yıllarca günlük veri
birkaç yüz KB tutar ve çok hızlı okunur. Tüm dosyalar üzerinde SQL çalıştırmak
için DuckDB kullanılır (bkz. `BarStore.query`).

Yazma atomiktir: önce geçici dosyaya yazılır, sonra tek hamlede asıl dosyanın
yerine konur. Yazma sırasında elektrik gitse bile eski dosya bozulmaz.
"""

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd

from borsa_asistani.core.logger import get_logger
from borsa_asistani.data.models import BAR_COLUMNS, Market, empty_bars, validate_bars

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class StoredSeries:
    """Depodaki bir enstrümanın özeti."""

    market: str
    symbol: str
    first: date
    last: date
    rows: int


class BarStore:
    """Enstrüman başına bir Parquet dosyası tutan fiyat deposu."""

    def __init__(self, root: Path):
        self.root = Path(root) / "bars"

    def path(self, market: Market | str, symbol: str) -> Path:
        return self.root / str(market) / f"{symbol}.parquet"

    def exists(self, market: Market | str, symbol: str) -> bool:
        return self.path(market, symbol).exists()

    def symbols(self, market: Market | str) -> list[str]:
        folder = self.root / str(market)
        return sorted(file.stem for file in folder.glob("*.parquet")) if folder.exists() else []

    def read(
        self,
        market: Market | str,
        symbol: str,
        start: date | None = None,
        end: date | None = None,
    ) -> pd.DataFrame:
        """Kayıtlı fiyatlar (standart biçimde). Kayıt yoksa boş tablo."""
        file = self.path(market, symbol)
        if not file.exists():
            return empty_bars()

        bars = validate_bars(pd.read_parquet(file, columns=BAR_COLUMNS))
        if start is not None:
            bars = bars[bars["date"] >= pd.Timestamp(start)]
        if end is not None:
            bars = bars[bars["date"] <= pd.Timestamp(end)]
        return bars.reset_index(drop=True)

    def last_date(self, market: Market | str, symbol: str) -> date | None:
        bars = self.read(market, symbol)
        return None if bars.empty else bars["date"].iloc[-1].date()

    def write(
        self,
        market: Market | str,
        symbol: str,
        bars: pd.DataFrame,
        replace: bool = False,
    ) -> int:
        """Fiyatları kaydeder; kayıttaki toplam gün sayısını döndürür.

        `replace=False` (varsayılan): mevcut kayıtla birleştirir. Aynı gün hem
        eskide hem yenide varsa YENİ değer geçerli olur (kaynak düzeltmesi).
        `replace=True`: mevcut kaydı tamamen siler, yalnızca yeni veriyi yazar.
        """
        new = validate_bars(bars)
        if not replace and self.exists(market, symbol):
            new = validate_bars(pd.concat([self.read(market, symbol), new], ignore_index=True))

        file = self.path(market, symbol)
        file.parent.mkdir(parents=True, exist_ok=True)
        tmp = file.with_suffix(".parquet.tmp")
        new.to_parquet(tmp, index=False)
        os.replace(tmp, file)
        log.debug("%s/%s: %d gün kaydedildi", market, symbol, len(new))
        return len(new)

    def summary(self, market: Market | str) -> list[StoredSeries]:
        """Depodaki tüm enstrümanların ilk/son günü ve satır sayısı."""
        result = []
        for symbol in self.symbols(market):
            bars = self.read(market, symbol)
            if bars.empty:
                continue
            result.append(
                StoredSeries(
                    market=str(market),
                    symbol=symbol,
                    first=bars["date"].iloc[0].date(),
                    last=bars["date"].iloc[-1].date(),
                    rows=len(bars),
                )
            )
        return result

    def query(self, sql: str) -> pd.DataFrame:
        """Tüm fiyat dosyaları üzerinde SQL çalıştırır.

        Sorguda `bars` adlı görünüm kullanılır; sütunları: market, symbol ve
        standart fiyat sütunları. Örnek:

            store.query("SELECT symbol, max(close) FROM bars GROUP BY symbol")
        """
        pattern = (self.root / "*" / "*.parquet").as_posix()
        with duckdb.connect() as con:
            if not any(self.root.glob("*/*.parquet")):
                con.execute(
                    "CREATE VIEW bars AS SELECT NULL::VARCHAR AS market, NULL::VARCHAR AS symbol, "
                    "NULL::TIMESTAMP AS date, NULL::DOUBLE AS open, NULL::DOUBLE AS high, "
                    "NULL::DOUBLE AS low, NULL::DOUBLE AS close, NULL::DOUBLE AS volume "
                    "WHERE false"
                )
            else:
                con.execute(
                    f"""
                    CREATE VIEW bars AS
                    SELECT
                        regexp_extract(replace(filename, '\\', '/'), '([^/]+)/[^/]+\\.parquet$', 1)
                            AS market,
                        regexp_extract(replace(filename, '\\', '/'), '([^/]+)\\.parquet$', 1)
                            AS symbol,
                        date, open, high, low, close, volume
                    FROM read_parquet('{pattern}', filename = true)
                    """
                )
            return con.execute(sql).df()
