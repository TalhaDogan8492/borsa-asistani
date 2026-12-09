"""Emir planlama: gün kapanışında, ertesi günün açılışı için ne alınıp satılacak?

Strateji her hisse için "tutmak istiyor muyum" (`hold`) ve sıralama puanı
(`score`) verir. Planlayıcı bunu risk kurallarıyla birleştirir:

1. Elde olup artık tutulmak istenmeyen hisseler satılır.
2. Tutulmak istenen ama elde olmayan hisseler puana göre sıralanır; boş yer,
   sektör sınırı ve bekleme süresine göre alınacaklar seçilir.
"""

import math
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from borsa_asistani.trading.risk import RiskConfig, position_budget


@dataclass(frozen=True, slots=True)
class Signal:
    hold: bool
    score: float


@dataclass(frozen=True, slots=True)
class BuyOrder:
    symbol: str
    budget: float


@dataclass(frozen=True, slots=True)
class Plan:
    sells: list[str] = field(default_factory=list)
    buys: list[BuyOrder] = field(default_factory=list)


def plan_orders(
    held: Iterable[str],
    signals: Mapping[str, Signal],
    equity: float,
    risk: RiskConfig,
    sectors: Mapping[str, str] | None = None,
    blocked: Iterable[str] = (),
) -> Plan:
    """Ertesi gün için satış ve alış listesi.

    Args:
        held: Elde tutulan hisseler.
        signals: Bugünün kapanışına göre her hissenin sinyali. Sinyali olmayan
            elde tutulan hisse satılmaz (veri yoksa karar verilmez).
        equity: Bugün kapanıştaki portföy değeri (pozisyon büyüklüğü için).
        risk: Risk kuralları.
        sectors: Hisse -> sektör adı.
        blocked: Bekleme süresindeki (yeniden girilmeyecek) hisseler.
    """
    held = sorted(set(held))
    sectors = sectors or {}
    blocked = set(blocked)

    sells = [s for s in held if s in signals and not signals[s].hold]
    keeping = [s for s in held if s not in sells]

    candidates = [
        (symbol, signal.score)
        for symbol, signal in signals.items()
        if signal.hold
        and symbol not in held
        and symbol not in blocked
        and signal.score is not None
        and math.isfinite(signal.score)
    ]
    candidates.sort(key=lambda item: (-item[1], item[0]))

    sector_count = Counter(sectors[s] for s in keeping if s in sectors)
    slots = risk.max_positions - len(keeping)
    budget = position_budget(equity, risk)
    buys: list[BuyOrder] = []
    for symbol, _score in candidates:
        if len(buys) >= slots:
            break
        sector = sectors.get(symbol)
        if sector and risk.max_per_sector is not None:
            if sector_count[sector] >= risk.max_per_sector:
                continue
            sector_count[sector] += 1
        buys.append(BuyOrder(symbol, budget))
    return Plan(sells=sells, buys=buys)
