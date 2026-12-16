"""Emir gerçekleşme kuralları (fiyat, lot, komisyon, stop).

Tüm fiyatlar aleyhimize hesaplanır: alış açılışın `slippage` kadar üstünden,
satış altından gerçekleşir. `use_ticks=True` ise fiyat piyasanın fiyat adımına
yuvarlanır; bu yalnızca gerçek (düzeltilmemiş) fiyatlarla anlamlıdır, yani
sanal cüzdanda açılır, geçmiş veriyle çalışan backtest'te kapalıdır.

Miktar her iki piyasada da tam sayıdır (BIST'te lot, ABD'de adet; kesirli hisse yok).
"""

import math
from dataclasses import dataclass

from borsa_asistani.core.markets import Market
from borsa_asistani.trading.ticks import round_to_tick


@dataclass(frozen=True, slots=True)
class Costs:
    commission_rate: float = 0.0015
    slippage: float = 0.001
    use_ticks: bool = False
    #: Fiyat adımı kuralının piyasası
    market: Market = Market.BIST


def can_trade(open_: float, high: float, low: float) -> bool:
    """O gün işlem yapılabilir mi? (Veri var ve tavan/taban kilidi yok.)"""
    if any(v is None or not math.isfinite(v) for v in (open_, high, low)):
        return False
    return high != low


def buy_price(open_: float, costs: Costs) -> float:
    price = open_ * (1 + costs.slippage)
    return round_to_tick(price, up=True, market=costs.market) if costs.use_ticks else price


def sell_price(reference: float, costs: Costs) -> float:
    price = reference * (1 - costs.slippage)
    return round_to_tick(price, up=False, market=costs.market) if costs.use_ticks else price


def shares_for(budget: float, cash: float, price: float, costs: Costs) -> int:
    """Bütçe ve nakitle alınabilecek tam lot/adet sayısı (komisyon dahil)."""
    if price <= 0:
        return 0
    return max(0, math.floor(min(budget, cash) / (price * (1 + costs.commission_rate))))


def buy_cost(shares: int, price: float, costs: Costs) -> float:
    """Alışta ödenen toplam (komisyon dahil)."""
    return shares * price * (1 + costs.commission_rate)


def sell_proceeds(shares: int, price: float, costs: Costs) -> float:
    """Satıştan eline geçen (komisyon düşülmüş)."""
    return shares * price * (1 - costs.commission_rate)


def stop_reference(open_: float, low: float, stop: float, entered_today: bool) -> float | None:
    """Stop tetiklendiyse satışın referans fiyatı, tetiklenmediyse None.

    Gün stopun altında açıldıysa (boşluklu düşüş) satış açılıştan olur; gün
    içinde stopa değdiyse stop seviyesinden. Bugün açılışta alınan pozisyon
    için açılış zaten alış fiyatıdır; yalnızca gün içi düşüş dikkate alınır.
    """
    if low > stop:
        return None
    if not entered_today and open_ <= stop:
        return open_
    return stop
