"""Desteklenen piyasalar ve her birinin sabit özellikleri.

Bir hisse ve bir portföy her zaman tek bir piyasaya aittir; tutarlar o piyasanın
para biriminde tutulur (BIST → TL, ABD → USD). Kur çevrimi yapılmaz.

Ayara bağlı değerler (takip edilen evren, kıyaslama, maliyetler, başlangıç
nakdi) `Settings.market_config()` ile alınır.
"""

from dataclasses import dataclass
from enum import StrEnum

from borsa_asistani.core.clock import BIST, NYSE, TradingCalendar


class Market(StrEnum):
    #: Borsa İstanbul hisseleri
    BIST = "BIST"
    #: ABD hisseleri (NYSE ve NASDAQ)
    US = "ABD"
    #: Kıyaslama serileri (XU100, SPY gibi); hisselerden ayrı tutulur
    INDEX = "ENDEKS"
    #: Hisse hareketlerini açıklayan etken serileri (kur, emtia, faiz); bkz. data/factors.py
    FACTOR = "ETKEN"


@dataclass(frozen=True, slots=True)
class MarketSpec:
    market: Market
    #: Ekranda gösterilen ad
    title: str
    #: Tutarların para birimi
    currency: str
    #: Hisse miktarının birimi ("lot" BIST'te 1 pay demektir)
    unit: str
    calendar: TradingCalendar
    #: Yardım metinlerinde örnek hisse kodu
    example: str


MARKETS: dict[Market, MarketSpec] = {
    Market.BIST: MarketSpec(Market.BIST, "Borsa İstanbul", "TL", "lot", BIST, "THYAO"),
    Market.US: MarketSpec(Market.US, "ABD (NYSE/NASDAQ)", "USD", "adet", NYSE, "AAPL"),
}

#: Hisse piyasaları (kıyaslama klasörü hariç), gösterim sırasıyla
STOCK_MARKETS: tuple[Market, ...] = tuple(MARKETS)

_ALIASES = {"BIST": Market.BIST, "TR": Market.BIST, "ABD": Market.US, "US": Market.US}


def spec(market: Market | str) -> MarketSpec:
    """Piyasanın özellikleri (hisse piyasası olmalı)."""
    try:
        return MARKETS[Market(market)]
    except (KeyError, ValueError):
        raise ValueError(f"Hisse piyasası değil: {market}") from None


def parse_market(text: str) -> Market:
    """Kullanıcının yazdığı piyasa adı (BIST, ABD; büyük/küçük harf fark etmez)."""
    market = _ALIASES.get(text.strip().upper().replace("İ", "I"))
    if market is None:
        names = ", ".join(m.value for m in STOCK_MARKETS)
        raise ValueError(f"Bilinmeyen piyasa: {text!r} (seçenekler: {names})")
    return market
