"""Hisse bilgileri (ad, sektör) deposu.

Sektör bilgisi sık değişmez; `borsa data sectors` ile ara sıra güncellenir ve
`<data_dir>/instruments.json` dosyasında tutulur.
"""

import json
import os
from pathlib import Path


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / "instruments.json"


def load_instruments(data_dir: Path) -> dict[str, dict[str, str]]:
    """Hisse kodu -> {"name": ..., "sector": ...}. Dosya yoksa boş."""
    file = _path(data_dir)
    if not file.exists():
        return {}
    return json.loads(file.read_text(encoding="utf-8"))


def load_sectors(data_dir: Path) -> dict[str, str]:
    """Hisse kodu -> sektör (sektörü bilinenler)."""
    return {
        s: info["sector"] for s, info in load_instruments(data_dir).items() if info.get("sector")
    }


def save_instruments(data_dir: Path, instruments: dict[str, dict[str, str]]) -> Path:
    file = _path(data_dir)
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(instruments, ensure_ascii=False, indent=2, sort_keys=True), "utf-8")
    os.replace(tmp, file)
    return file
