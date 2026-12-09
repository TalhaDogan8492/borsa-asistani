"""Borsa Asistanı: BIST üzerinde sanal cüzdanla çalışan kişisel borsa asistanı."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("borsa-asistani")
except PackageNotFoundError:  # paket kurulmadan doğrudan kaynak koddan çalıştırılırsa
    __version__ = "0.0.0"
