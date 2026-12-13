"""Fiyat adımı (tick) kuralları, piyasa başına.

Emir fiyatları geçerli adıma yuvarlanır: alışta yukarı, satışta aşağı (her zaman
aleyhimize). Yalnızca gerçek (düzeltilmemiş) fiyatlarla çalışan sanal cüzdanda
kullanılır; backtest'te kapalıdır (bkz. `backtest.engine`).

- BIST: fiyat aralığına göre değişen adım tablosu (bkz. `backtest.bist_rules`).
- ABD: 1 USD ve üstünde 0,01 USD; altında 0,0001 USD (Reg NMS kuralı 612).
"""

import math

from borsa_asistani.backtest import bist_rules
from borsa_asistani.core.markets import Market


def tick_size(price: float, market: Market = Market.BIST) -> float:
    """Fiyatın bulunduğu aralıktaki fiyat adımı."""
    if market is Market.US:
        return 0.01 if price >= 1.0 else 0.0001
    return bist_rules.tick_size(price)


def round_to_tick(price: float, up: bool, market: Market = Market.BIST) -> float:
    """Fiyatı geçerli adıma yuvarlar (`up=True`: yukarı, alış için)."""
    tick = tick_size(price, market)
    steps = price / tick
    # Kayan nokta hatası yüzünden 10.000000001 gibi değerler bir adım kaymasın
    steps = math.ceil(steps - 1e-9) if up else math.floor(steps + 1e-9)
    return round(steps * tick, 4)
