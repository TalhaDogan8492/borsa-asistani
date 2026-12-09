"""Borsa İstanbul pay piyasası işlem kuralları.

Fiyat adımı (tick): Bir hissenin fiyatı yalnızca belirli adımlarla değişebilir.
Adım büyüklüğü fiyat aralığına bağlıdır. Emir fiyatları bu adımlara yuvarlanır:
alışta yukarı, satışta aşağı (her zaman aleyhimize).

Not: Bu kurallar yalnızca gerçek (düzeltilmemiş) fiyatlarla anlamlıdır. Backtest
düzeltilmiş geçmiş fiyatlarla çalıştığı için adım yuvarlaması orada UYGULANMAZ
(bkz. `engine.py`); fiyat adımı maliyeti kayma oranının içinde varsayılır.

Takas (T+2): Satıştan gelen para iki iş günü sonra hesaba geçer, ancak alışlar da
T+2'de ödendiği için satış parasıyla aynı gün yeni hisse alınabilir. Bu yüzden
T+2 portföy içi alım-satımı kısıtlamaz; yalnızca nakit çekmeyi etkiler ve
backtest'te ayrıca modellenmez.
"""

import math

#: (alt sınır, adım) — fiyat alt sınıra eşit veya büyükse o adım geçerlidir
TICK_TABLE: tuple[tuple[float, float], ...] = (
    (2500.0, 2.50),
    (1000.0, 1.00),
    (500.0, 0.50),
    (250.0, 0.25),
    (100.0, 0.10),
    (50.0, 0.05),
    (20.0, 0.02),
    (0.0, 0.01),
)


def tick_size(price: float) -> float:
    """Fiyatın bulunduğu aralıktaki fiyat adımı."""
    for floor, tick in TICK_TABLE:
        if price >= floor:
            return tick
    return TICK_TABLE[-1][1]


def round_to_tick(price: float, up: bool) -> float:
    """Fiyatı geçerli adıma yuvarlar (`up=True`: yukarı, alış için)."""
    tick = tick_size(price)
    steps = price / tick
    # Kayan nokta hatası yüzünden 10.000000001 gibi değerler bir adım kaymasın
    steps = math.ceil(steps - 1e-9) if up else math.floor(steps + 1e-9)
    return round(steps * tick, 2)
