"""Öneri isteğinin okunması: `50000 TL 3a`, `2.000 USD 1 ay`, `50 bin TL 1 hafta`.

Para birimi piyasayı belirler (TL → BIST, USD → ABD); kur çevrimi yapılmaz. Süreler
tahmin modellerindekilerle aynıdır: 1 hafta, 1 ay, 3 ay.
"""

import re
from dataclasses import dataclass

from borsa_asistani.core.markets import STOCK_MARKETS, Market, spec
from borsa_asistani.forecast.features import HORIZONS

USAGE = (
    "Kullanım: /oner <tutar> <TL|USD> <süre>\n"
    "Süre: 1h (1 hafta), 1a (1 ay) veya 3a (3 ay)\n"
    "Örnek: /oner 50000 TL 3a · /oner 2000 USD 1a"
)
#: Bundan büyük tutar yazım hatası sayılır
MAX_AMOUNT = 1e9

_CURRENCIES = {
    **dict.fromkeys(("tl", "try", "₺", "lira"), "TL"),
    **dict.fromkeys(("usd", "$", "dolar"), "USD"),
}
_MULTIPLIERS = {None: 1, "bin": 1_000, "milyon": 1_000_000}
_REQUEST = re.compile(
    r"(?P<amount>\d[\d.,]*)\s*(?P<times>bin|milyon)?\s*"
    r"(?P<currency>tl|try|₺|lira|usd|\$|dolar)\s*"
    r"(?P<count>\d+)\s*(?P<unit>hafta|ay|h|a)(?:lik)?"
)


class RequestError(ValueError):
    """İstek anlaşılamadı; mesajı kullanıcıya gösterilir."""


@dataclass(frozen=True, slots=True)
class Request:
    amount: float
    market: Market
    #: Süre anahtarı: "1h", "1a", "3a"
    horizon: str


def parse_amount(text: str) -> float:
    """Tutar: `50000`, `50.000`, `1.250,50`, `1,000`, `1250.5`.

    Üçer basamaklı gruplar binlik ayırıcı sayılır (nokta da olsa virgül de olsa).
    """
    for thousands, decimal in ((".", ","), (",", ".")):
        grouped = rf"\d{{1,3}}(\{thousands}\d{{3}})+(\{decimal}\d+)?"
        if re.fullmatch(grouped, text):
            return float(text.replace(thousands, "").replace(decimal, "."))
    if re.fullmatch(r"\d+([.,]\d+)?", text):
        return float(text.replace(",", "."))
    raise RequestError(f"Tutar anlaşılamadı: {text}")


def parse_request(text: str) -> Request:
    # "BİN", "BIN", "aylık" gibi yazımlar: ı/i ayrımı burada anlam taşımıyor
    cleaned = " ".join(text.replace("İ", "i").lower().replace("ı", "i").split())
    match = _REQUEST.fullmatch(cleaned)
    if match is None:
        raise RequestError("İstek anlaşılamadı.")
    horizon = f"{match['count']}{match['unit'][0]}"
    if horizon not in HORIZONS:
        raise RequestError("Süre 1h (1 hafta), 1a (1 ay) veya 3a (3 ay) olmalı.")
    amount = parse_amount(match["amount"]) * _MULTIPLIERS[match["times"]]
    if not 0 < amount <= MAX_AMOUNT:
        raise RequestError("Tutar 0'dan büyük ve en fazla 1 milyar olmalı.")
    currency = _CURRENCIES[match["currency"]]
    market = next(m for m in STOCK_MARKETS if spec(m).currency == currency)
    return Request(amount=amount, market=market, horizon=horizon)
