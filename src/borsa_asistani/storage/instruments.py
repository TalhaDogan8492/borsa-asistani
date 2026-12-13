"""Hisse bilgileri (ad, sektör) deposu.

Bilgiler `<data_dir>/instruments.json` dosyasında piyasa başına tutulur:

    {"BIST": {"THYAO": {"sector": "..."}}, "ABD": {"AAPL": {"name": "...", "sector": "...",
                                                             "added": "1982-11-30"}}}

BIST sektörleri `borsa data sectors` ile ara sıra güncellenir; ABD'de ad, sektör
ve endekse giriş günü hisse listesiyle birlikte gelir. Eski sürümlerin piyasasız (düz) dosyası
BIST bilgisi olarak okunur ve ilk kayıtta yeni biçime geçer.
"""

import json
import os
from collections.abc import Iterable
from datetime import date
from pathlib import Path

from borsa_asistani.data.models import Instrument, Market

Info = dict[str, str]


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / "instruments.json"


def _load_all(data_dir: Path) -> dict[str, dict[str, Info]]:
    file = _path(data_dir)
    if not file.exists():
        return {}
    data = json.loads(file.read_text(encoding="utf-8"))
    markets = {m.value for m in Market}
    if data and not set(data) <= markets:
        return {Market.BIST.value: data}  # eski biçim: yalnızca BIST
    return data


def load_instruments(data_dir: Path, market: Market = Market.BIST) -> dict[str, Info]:
    """Hisse kodu -> {"name": ..., "sector": ...}. Kayıt yoksa boş."""
    return dict(_load_all(data_dir).get(str(market), {}))


def load_entry_dates(data_dir: Path, market: Market) -> dict[str, date]:
    """Hisse kodu -> takip edilen endekse giriş günü (bilinenler)."""
    result = {}
    for symbol, info in load_instruments(data_dir, market).items():
        try:
            result[symbol] = date.fromisoformat(info["added"])
        except (KeyError, ValueError):
            continue
    return result


def load_sectors(data_dir: Path, market: Market = Market.BIST) -> dict[str, str]:
    """Hisse kodu -> sektör (sektörü bilinenler)."""
    return {
        s: info["sector"]
        for s, info in load_instruments(data_dir, market).items()
        if info.get("sector")
    }


def save_instruments(
    data_dir: Path, instruments: dict[str, Info], market: Market = Market.BIST
) -> Path:
    """Bir piyasanın bilgilerini kaydeder (diğer piyasalarınkine dokunmaz)."""
    data = _load_all(data_dir)
    data[str(market)] = instruments
    file = _path(data_dir)
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), "utf-8")
    os.replace(tmp, file)
    return file


def merge_instruments(data_dir: Path, items: Iterable[Instrument], market: Market) -> int:
    """Kaynağın verdiği ad ve sektörleri kayda işler; değişen hisse sayısını döndürür."""
    instruments = load_instruments(data_dir, market)
    changed = 0
    for item in items:
        info = instruments.setdefault(item.symbol, {})
        before = dict(info)
        if item.name:
            info["name"] = item.name
        if item.sector:
            info["sector"] = item.sector
        if item.added:
            info["added"] = item.added.isoformat()
        changed += info != before
    if changed:
        save_instruments(data_dir, instruments, market)
    return changed
