"""Alım-satım stratejileri.

Yeni strateji eklemek için `Strategy`'den türetip `STRATEGIES` sözlüğüne ekleyin.
"""

from borsa_asistani.strategies.base import Strategy
from borsa_asistani.strategies.mean_reversion import MeanReversion
from borsa_asistani.strategies.trend import TrendFollowing

STRATEGIES: dict[str, type[Strategy]] = {
    TrendFollowing.name: TrendFollowing,
    MeanReversion.name: MeanReversion,
}


def get_strategy(name: str) -> Strategy:
    """Adıyla (ör. "trend") varsayılan ayarlı bir strateji örneği."""
    try:
        return STRATEGIES[name.lower()]()
    except KeyError:
        known = ", ".join(sorted(STRATEGIES))
        raise ValueError(f"Bilinmeyen strateji: {name}. Seçenekler: {known}") from None


__all__ = ["STRATEGIES", "MeanReversion", "Strategy", "TrendFollowing", "get_strategy"]
