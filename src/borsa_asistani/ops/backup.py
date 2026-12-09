"""Yedekleme ve geri yükleme.

Yedek, `<veri>/yedekler/borsa-YYYYAAGG-SSDDss.zip` dosyasıdır. İçinde:
- `portfoy.sqlite`: sanal portföyler (SQLite'ın kendi yedekleme API'siyle alınır,
  program çalışırken bile tutarlı kopya olur)
- `instruments.json`: hisse sektörleri (`borsa data sectors` ~17 dakika sürüyor)

Fiyat verisi yedeklenmez; kaynaktan yeniden indirilebilir (`borsa data update`).
"""

import os
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

BACKUP_DIR = "yedekler"
PREFIX = "borsa-"
DATABASE = "portfoy.sqlite"
INSTRUMENTS = "instruments.json"
FILES = (DATABASE, INSTRUMENTS)


class BackupError(RuntimeError):
    pass


def backup_dir(data_dir: Path) -> Path:
    return Path(data_dir) / BACKUP_DIR


def _copy_database(source: Path, target: Path) -> None:
    with (
        closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)) as src,
        closing(sqlite3.connect(target)) as dst,
    ):
        src.backup(dst)


def create_backup(data_dir: Path, keep: int | None = 14, now: datetime | None = None) -> Path:
    """Yedek alır, en yeni `keep` yedek dışındakileri siler; yedeğin yolunu döndürür."""
    data_dir = Path(data_dir)
    present = [name for name in FILES if (data_dir / name).exists()]
    if not present:
        raise BackupError(f"Yedeklenecek dosya yok ({data_dir})")

    folder = backup_dir(data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    if now is None:
        from borsa_asistani.core import clock  # İstanbul saati (imajda sistem saat dilimi yok)

        now = clock.now()
    stamp = now.strftime("%Y%m%d-%H%M%S")
    target = folder / f"{PREFIX}{stamp}.zip"
    counter = 1
    while target.exists():  # aynı saniyede ikinci yedek (ör. geri yükleme öncesi) ezmesin
        target = folder / f"{PREFIX}{stamp}-{counter}.zip"
        counter += 1
    tmp = target.with_suffix(".zip.tmp")
    with (
        tempfile.TemporaryDirectory() as work,
        zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf,
    ):
        for name in present:
            source = data_dir / name
            if name == DATABASE:
                copy = Path(work) / name
                _copy_database(source, copy)
                source = copy
            zf.write(source, name)
    os.replace(tmp, target)
    if keep is not None:
        prune(data_dir, keep)
    return target


def _order(path: Path) -> tuple[str, int]:
    """`borsa-20261201-185000-1.zip` → ("20261201-185000", 1); sıra numarası yoksa 0."""
    parts = path.stem.removeprefix(PREFIX).split("-")
    counter = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
    return "-".join(parts[:2]), counter


def list_backups(data_dir: Path) -> list[Path]:
    """Yedekler, en yenisi başta."""
    folder = backup_dir(data_dir)
    if not folder.exists():
        return []
    return sorted(folder.glob(f"{PREFIX}*.zip"), key=_order, reverse=True)


def prune(data_dir: Path, keep: int) -> list[Path]:
    """En yeni `keep` yedeği bırakıp gerisini siler; silinenleri döndürür."""
    if keep < 1:
        raise ValueError("En az bir yedek saklanmalı")
    removed = list_backups(data_dir)[keep:]
    for path in removed:
        path.unlink()
    return removed


def _check_database(path: Path) -> None:
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            result = db.execute("PRAGMA integrity_check").fetchone()[0]
            db.execute("SELECT count(*) FROM portfolios").fetchone()
    except sqlite3.DatabaseError as exc:
        raise BackupError(f"Yedekteki veritabanı okunamadı: {exc}") from exc
    if result != "ok":
        raise BackupError(f"Yedekteki veritabanı bozuk: {result}")


def restore_backup(archive: Path, data_dir: Path) -> list[str]:
    """Yedeği veri klasörüne geri yükler; geri yüklenen dosya adlarını döndürür.

    Önce yedek doğrulanır, sonra mevcut durumun yedeği alınır (geri dönüş için),
    en son dosyalar yerine konur. Bot ve web paneli kapalıyken çalıştırılmalı.
    """
    archive, data_dir = Path(archive), Path(data_dir)
    try:
        with zipfile.ZipFile(archive) as zf:
            names = zf.namelist()
            unknown = sorted(set(names) - set(FILES))
            if unknown or not names:
                raise BackupError(f"Bu bir borsa yedeği değil (beklenmeyen içerik: {unknown})")
            with tempfile.TemporaryDirectory() as work:
                zf.extractall(work, members=names)
                if DATABASE in names:
                    _check_database(Path(work) / DATABASE)
                if any((data_dir / name).exists() for name in FILES):
                    create_backup(data_dir, keep=None)
                data_dir.mkdir(parents=True, exist_ok=True)
                for name in names:
                    tmp = data_dir / f"{name}.geri-yukleniyor"
                    shutil.copyfile(Path(work) / name, tmp)
                    try:
                        os.replace(tmp, data_dir / name)
                    except PermissionError as exc:  # Windows: dosya başka bir süreçte açık
                        tmp.unlink(missing_ok=True)
                        raise BackupError(
                            f"{name} kullanımda; önce bot ve web panelini durdurun"
                        ) from exc
    except zipfile.BadZipFile as exc:
        raise BackupError(f"Yedek dosyası açılamadı: {exc}") from exc
    return sorted(names)
