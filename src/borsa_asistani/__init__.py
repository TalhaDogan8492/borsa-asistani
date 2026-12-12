"""Borsa Asistanı: BIST üzerinde sanal cüzdanla çalışan kişisel borsa asistanı."""

import os
from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("borsa-asistani")
except PackageNotFoundError:  # paket kurulmadan doğrudan kaynak koddan çalıştırılırsa
    __version__ = "0.0.0"


def version_text() -> str:
    """Sürüm; Docker imajında derlendiği commit'in kısa kimliğiyle (ör. `0.1.0 (a1b2c3d)`)."""
    revision = os.environ.get("BORSA_REVISION", "").strip()[:7]
    return f"{__version__} ({revision})" if revision else __version__
