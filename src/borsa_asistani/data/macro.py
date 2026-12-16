"""Makro veriler: faiz ve enflasyon (hisse hareketlerinin arka planı).

Kaynaklar anahtar gerektirmez:
- Türkiye: TCMB politika faizi ve TÜFE, `borsapy` üzerinden (TCMB ve TÜİK sayfaları).
- ABD: Fed faiz oranı (FEDFUNDS) ve TÜFE (CPIAUCSL), FRED'in herkese açık CSV indirmesi.

Bu veriler ayda bir ya da daha seyrek değişir; günlük regresyona girmez, `/neden`
yanıtında bağlam olarak gösterilir. Günlük döngüde güncellenir ve
`<veri>/makro.json` dosyasında saklanır; kaynağa ulaşılamazsa son kayıt kullanılır.
"""

import csv
import io
import json
import os
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from borsa_asistani.core.logger import get_logger
from borsa_asistani.core.markets import Market
from borsa_asistani.data.base import DataSourceError

log = get_logger(__name__)

FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}"
USER_AGENT = "borsa-asistani/0.1 (kisisel kullanim)"


@dataclass(frozen=True, slots=True)
class MacroValue:
    key: str
    title: str
    #: Yüzde olarak değer (ör. 36.0 = %36)
    value: float
    #: Değerin ait olduğu gün (faizde son değişiklik günü, enflasyonda ay başı)
    as_of: date
    #: Bir önceki değer (faizde değişiklikten önceki, enflasyonda bir önceki ay)
    previous: float | None = None
    #: Ek bilgi (ör. aylık enflasyon)
    note: str = ""
    #: Aylık veri mi (gösterimde gün yerine ay yazılır)
    monthly: bool = False


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / "makro.json"


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if number != number else number  # NaN


def _monthly_note(value: float | None) -> str:
    if value is None:
        return ""
    return f"aylık {'-' if value < 0 else ''}%{abs(value):.2f}".replace(".", ",")


def tr_values(client: Any = None) -> list[MacroValue]:
    """TCMB politika faizi ve TÜFE (yıllık, aylık)."""
    if client is None:
        import borsapy as client
    values = []
    rates = client.TCMB().history("policy")
    rates = rates[[_num(v) is not None for v in rates["lending"]]]
    if rates.empty:
        raise DataSourceError("TCMB politika faizi geçmişi boş")
    last_day = pd.Timestamp(rates.index[-1]).date()
    values.append(
        MacroValue(
            "TCMB_FAIZ",
            "TCMB politika faizi",
            float(rates["lending"].iloc[-1]),
            last_day,
            previous=float(rates["lending"].iloc[-2]) if len(rates) > 1 else None,
        )
    )
    cpi = client.Inflation().tufe(limit=2).sort_index()
    if not cpi.empty:
        monthly = _num(cpi["MonthlyInflation"].iloc[-1])
        values.append(
            MacroValue(
                "TR_TUFE",
                "TÜFE (yıllık)",
                float(cpi["YearlyInflation"].iloc[-1]),
                pd.Timestamp(cpi.index[-1]).date(),
                previous=_num(cpi["YearlyInflation"].iloc[-2]) if len(cpi) > 1 else None,
                note=_monthly_note(monthly),
                monthly=True,
            )
        )
    return values


def download_text(url: str, timeout: float = 30.0) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8")


def parse_fred(text: str) -> pd.Series:
    """FRED CSV'si (tarih, değer) → tarih dizinli seri; boş değerler (".") atılır."""
    rows = list(csv.reader(io.StringIO(text)))
    if len(rows) < 2:
        raise DataSourceError("FRED verisi boş")
    data = {}
    for row in rows[1:]:
        if len(row) >= 2 and (value := _num(row[1])) is not None:
            data[pd.Timestamp(row[0])] = value
    if not data:
        raise DataSourceError("FRED verisinde değer yok")
    return pd.Series(data).sort_index()


def us_values(fetch: Callable[[str], str] = download_text) -> list[MacroValue]:
    """Fed faiz oranı (aylık ortalama) ve ABD TÜFE'si (yıllık değişim)."""
    funds = parse_fred(fetch(FRED_CSV.format(series="FEDFUNDS")))
    cpi = parse_fred(fetch(FRED_CSV.format(series="CPIAUCSL")))
    values = [
        MacroValue(
            "FED_FAIZ",
            "Fed faiz oranı (aylık ort.)",
            float(funds.iloc[-1]),
            funds.index[-1].date(),
            previous=float(funds.iloc[-2]) if len(funds) > 1 else None,
            monthly=True,
        )
    ]
    yearly = (cpi / cpi.shift(12) - 1).dropna() * 100
    if not yearly.empty:
        monthly = (cpi.iloc[-1] / cpi.iloc[-2] - 1) * 100 if len(cpi) > 1 else None
        values.append(
            MacroValue(
                "ABD_TUFE",
                "ABD TÜFE (yıllık)",
                round(float(yearly.iloc[-1]), 2),
                yearly.index[-1].date(),
                previous=round(float(yearly.iloc[-2]), 2) if len(yearly) > 1 else None,
                note=_monthly_note(monthly),
                monthly=True,
            )
        )
    return values


FETCHERS: dict[Market, Callable[[], list[MacroValue]]] = {
    Market.BIST: tr_values,
    Market.US: us_values,
}


def _load_all(data_dir: Path) -> dict[str, Any]:
    file = _path(data_dir)
    if not file.exists():
        return {}
    try:
        return json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("makro.json okunamadı; yeniden oluşturulacak")
        return {}


def update_macro(
    data_dir: Path,
    market: Market,
    fetch: Callable[[], list[MacroValue]] | None = None,
    now: Callable[[], datetime] = datetime.now,
) -> list[MacroValue]:
    """Piyasanın makro verisini indirir ve kaydeder. Hata olursa kayıttakini döndürür."""
    fetch = fetch or FETCHERS[market]
    try:
        values = fetch()
    except Exception as exc:
        log.warning("%s makro verisi alınamadı: %s", market, exc)
        return load_macro(data_dir, market)
    data = _load_all(data_dir)
    data[str(market)] = {
        "fetched": now().isoformat(timespec="seconds"),
        "values": [{**asdict(v), "as_of": v.as_of.isoformat()} for v in values],
    }
    file = _path(data_dir)
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    os.replace(tmp, file)
    return values


def load_macro(data_dir: Path, market: Market) -> list[MacroValue]:
    """Kayıtlı makro veriler (kayıt yoksa boş)."""
    entry = _load_all(data_dir).get(str(market), {})
    values = []
    for item in entry.get("values", []):
        try:
            values.append(MacroValue(**{**item, "as_of": date.fromisoformat(item["as_of"])}))
        except (TypeError, KeyError, ValueError):
            continue
    return values
