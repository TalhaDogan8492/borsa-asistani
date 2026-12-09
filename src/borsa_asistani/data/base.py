"""Veri kaynağı sözleşmesi.

Yeni bir kaynak (TEFAS, başka bir sağlayıcı...) eklemek için bu arayüzü
uygulamak yeterlidir; güncelleyici ve depo kaynağın ne olduğunu bilmez.
"""

from datetime import date
from typing import Protocol

import pandas as pd

from borsa_asistani.data.models import Instrument, Market


class DataSourceError(RuntimeError):
    """Kaynaktan veri alınamadı (ağ hatası, bilinmeyen sembol...)."""


class DataSource(Protocol):
    name: str
    market: Market

    def list_instruments(self) -> list[Instrument]:
        """Takip edilen enstrümanlar."""
        ...

    def fetch_bars(self, symbol: str, start: date | None = None) -> pd.DataFrame:
        """`start` gününden (verilmezse kaynaktaki en eski günden) bugüne günlük fiyatlar.

        Dönen tablo `validate_bars` ile standart biçime getirilmiş olmalı ve
        henüz kapanmamış seansın yarım mumunu içermemelidir.
        """
        ...
