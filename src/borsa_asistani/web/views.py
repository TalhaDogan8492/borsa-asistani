"""Web sayfalarının verisi.

Buradaki fonksiyonlar veritabanından ve fiyat deposundan okur, şablonlara
verilecek sözlükleri ve grafik verisini (JSON'a uygun listeler) hazırlar;
hiçbir şey yazmaz.
"""

import contextlib
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from borsa_asistani.analysis.explain import EventFetcher, explain
from borsa_asistani.analysis.factors import SPECIFIC, WINDOW_TITLES
from borsa_asistani.analysis.indicators import sma
from borsa_asistani.analysis.snapshot import snapshot
from borsa_asistani.core.config import Settings
from borsa_asistani.core.markets import STOCK_MARKETS, Market, spec
from borsa_asistani.data.factors import FACTORS
from borsa_asistani.forecast.features import HORIZON_TITLES
from borsa_asistani.notify.messages import exposure_text
from borsa_asistani.portfolio.db import Event, Order, OrderSide, OrderStatus, Portfolio
from borsa_asistani.portfolio.manager import get_portfolio, list_portfolios
from borsa_asistani.portfolio.stats import (
    benchmark_closes,
    equity_curve,
    portfolio_stats,
    scaled_benchmark,
)
from borsa_asistani.recommend.service import outcomes
from borsa_asistani.storage.bars import BarStore

#: BIST: THYAO; ABD: F, BRK-B
SYMBOL_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9.-]{0,9}$")
REPORT_PATTERN = re.compile(r"^[\w.-]+\.html$")
ORDER_LIMIT = 300


def _time(day) -> str:
    return pd.Timestamp(day).strftime("%Y-%m-%d")


def _points(series: pd.Series, scale: float = 1.0, shift: float = 0.0) -> list[dict]:
    """Grafik noktaları: [{"time": "YYYY-AA-GG", "value": ...}] (NaN'lar atlanır)."""
    return [
        {"time": _time(day), "value": round(float(value) * scale + shift, 4)}
        for day, value in series.items()
        if pd.notna(value) and math.isfinite(value)
    ]


# --- özet ve portföy ---------------------------------------------------------------


def stock_url(symbol: str, market: Market | str = Market.BIST) -> str:
    """Hisse sayfasının adresi (BIST dışı piyasalarda piyasa da belirtilir)."""
    url = f"/hisse/{symbol}"
    return url if Market(market) is Market.BIST else f"{url}?piyasa={Market(market).value}"


def find_market(store: BarStore, symbol: str, preferred: str | None = None) -> Market | None:
    """Hissenin verisinin bulunduğu piyasa (önce `preferred`, sonra BIST, ABD)."""
    order = list(STOCK_MARKETS)
    if preferred is not None:
        with contextlib.suppress(ValueError):  # bilinmeyen piyasa: varsayılan sıra
            order.insert(0, spec(preferred.upper()).market)
    return next((m for m in order if store.exists(m, symbol)), None)


def dashboard(db: Session, store: BarStore, settings: Settings) -> dict:
    portfolios = list_portfolios(db)
    benchmarks = {}
    for market in {Market(p.market) for p in portfolios}:
        name = settings.market_config(market).benchmark
        benchmarks[market] = (name, store.read(Market.INDEX, name))
    cards = []
    for p in portfolios:
        name, bars = benchmarks[Market(p.market)]
        cards.append({"portfolio": p, "stats": portfolio_stats(p, bars), "benchmark": name})

    series = []
    for p in portfolios:
        curve = equity_curve(p)
        if len(curve):
            series.append({"name": p.name, "points": _points(curve / p.initial_cash - 1, 100)})
    bench_series = []
    for market in STOCK_MARKETS:
        mine = [p for p in portfolios if p.market == market.value]
        started = [p.first_session for p in mine if p.first_session]
        ended = [p.last_session for p in mine if p.last_session]
        if market not in benchmarks or not started or not ended:
            continue
        name, bars = benchmarks[market]
        closes = benchmark_closes(bars)
        if not closes.empty:
            scaled = scaled_benchmark(closes, min(started), max(ended), 1.0)
            bench_series.append({"name": name, "points": _points(scaled - 1, 100)})

    events = list(db.scalars(select(Event).order_by(Event.id.desc()).limit(10)))
    everything = list_portfolios(db, include_recommendations=True)
    pending = [(p, order) for p in everything for order in p.pending_orders]
    return {
        "cards": cards,
        "chart": {"kind": "returns", "series": series, "benchmarks": bench_series},
        "events": [(event.portfolio.name, event) for event in events],
        "pending": pending,
        "recommendations": list(reversed(outcomes(db, store, settings))),
        "horizons": HORIZON_TITLES,
    }


@dataclass(frozen=True, slots=True)
class PositionRow:
    symbol: str
    shares: int
    entry_date: date
    entry_price: float
    price: float
    change: float
    value: float
    weight: float
    stop: float | None
    sector: str | None


def portfolio_page(
    db: Session,
    store: BarStore,
    name: str,
    settings: Settings,
    sectors_of: Callable[[Market], Mapping[str, str]],
) -> dict | None:
    portfolio = get_portfolio(db, name)
    if portfolio is None:
        return None
    market = Market(portfolio.market)
    sectors = sectors_of(market)
    benchmark_name = settings.market_config(market).benchmark
    benchmark = store.read(Market.INDEX, benchmark_name)
    stats = portfolio_stats(portfolio, benchmark)
    curve = equity_curve(portfolio)
    bench_points: list[dict] = []
    closes = benchmark_closes(benchmark)
    if len(curve) and not closes.empty:
        scaled = scaled_benchmark(
            closes, portfolio.first_session, portfolio.last_session, portfolio.initial_cash
        )
        bench_points = _points(scaled)
    rows = [
        PositionRow(
            symbol=p.symbol,
            shares=p.shares,
            entry_date=p.entry_date,
            entry_price=p.entry_price,
            price=p.mark_price,
            change=p.mark_price / p.entry_price - 1,
            value=p.value,
            weight=p.value / stats.equity if stats.equity else 0.0,
            stop=p.stop_price,
            sector=sectors.get(p.symbol),
        )
        for p in sorted(portfolio.positions, key=lambda p: p.value, reverse=True)
    ]
    return {
        "portfolio": portfolio,
        "stats": stats,
        "recommendation": portfolio.recommendation,
        "horizons": HORIZON_TITLES,
        "benchmark": benchmark_name,
        "positions": rows,
        "pending": portfolio.pending_orders,
        "trades": list(reversed(portfolio.trades)),
        "events": list(reversed(portfolio.events))[:50],
        "chart": {
            "kind": "equity",
            "series": [{"name": portfolio.name, "points": _points(curve)}],
            "benchmarks": [{"name": benchmark_name, "points": bench_points}],
        },
    }


# --- sinyal (emir) geçmişi -------------------------------------------------------------


def order_history(
    db: Session,
    portfolio: str | None = None,
    status: str | None = None,
    symbol: str | None = None,
    limit: int = ORDER_LIMIT,
) -> list[tuple[str, Order]]:
    query = select(Portfolio.name, Order).join(Order.portfolio)
    if portfolio:
        query = query.where(Portfolio.name == portfolio)
    if status:
        query = query.where(Order.status == status)
    if symbol:
        query = query.where(Order.symbol.startswith(symbol.upper()))
    query = query.order_by(Order.plan_date.desc(), Order.id.desc()).limit(limit)
    return [(name, order) for name, order in db.execute(query)]


ORDER_STATUSES = [OrderStatus.PENDING, OrderStatus.FILLED, OrderStatus.CANCELLED]


# --- hisseler -------------------------------------------------------------------------


def stock_list(
    store: BarStore, sectors: Mapping[str, str], market: Market = Market.BIST
) -> list[dict]:
    """Piyasanın hisselerinin son fiyatı, günlük ve ~1 aylık (21 işlem günü) değişimi."""
    market = spec(market).market  # yalnızca bilinen piyasa adı sorguya girer
    frame = store.query(
        f"""
        WITH ranked AS (
            SELECT symbol, date, close,
                   row_number() OVER (PARTITION BY symbol ORDER BY date DESC) AS n
            FROM bars WHERE market = '{market.value}'
        )
        SELECT symbol,
               max(date) FILTER (WHERE n = 1) AS last_date,
               max(close) FILTER (WHERE n = 1) AS close,
               max(close) FILTER (WHERE n = 2) AS previous,
               max(close) FILTER (WHERE n = 22) AS month_ago
        FROM ranked WHERE n <= 22
        GROUP BY symbol ORDER BY symbol
        """
    )
    rows = []
    for row in frame.itertuples(index=False):
        rows.append(
            {
                "symbol": row.symbol,
                "url": stock_url(row.symbol, market),
                "sector": sectors.get(row.symbol),
                "day": pd.Timestamp(row.last_date).date(),
                "close": row.close,
                "change": row.close / row.previous - 1 if pd.notna(row.previous) else None,
                "month": row.close / row.month_ago - 1 if pd.notna(row.month_ago) else None,
            }
        )
    return rows


def stock_page(
    db: Session,
    store: BarStore,
    symbol: str,
    sectors_of: Callable[[Market], Mapping[str, str]],
    preferred: str | None = None,
) -> dict | None:
    if not SYMBOL_PATTERN.match(symbol):
        return None
    market = find_market(store, symbol, preferred)
    if market is None:
        return None
    bars = store.read(market, symbol)
    if bars.empty:
        return None
    sectors = sectors_of(market)
    indexed = bars.set_index("date")
    close = indexed["close"]
    candles = [
        {
            "time": _time(day),
            "open": round(float(r.open), 4),
            "high": round(float(r.high), 4),
            "low": round(float(r.low), 4),
            "close": round(float(r.close), 4),
        }
        for day, r in indexed.iterrows()
    ]
    volume = [
        {"time": _time(day), "value": float(r.volume), "up": bool(r.close >= r.open)}
        for day, r in indexed.iterrows()
    ]

    holdings = []
    markers = []
    fills = []
    for portfolio in list_portfolios(db, market, include_recommendations=True):
        for position in portfolio.positions:
            if position.symbol == symbol:
                holdings.append((portfolio.name, position))
        for order in portfolio.orders:
            if order.symbol != symbol or order.status != OrderStatus.FILLED:
                continue
            fills.append((portfolio.name, order))
            buy = order.side == OrderSide.BUY
            markers.append(
                {
                    "time": _time(order.fill_date),
                    "position": "belowBar" if buy else "aboveBar",
                    "shape": "arrowUp" if buy else "arrowDown",
                    "side": "buy" if buy else "sell",
                }
            )
    markers.sort(key=lambda m: m["time"])
    fills.sort(key=lambda item: item[1].fill_date, reverse=True)
    return {
        "symbol": symbol,
        "market": spec(market),
        "sector": sectors.get(symbol),
        "snap": snapshot(bars),
        "holdings": holdings,
        "fills": fills,
        "chart": {
            "kind": "stock",
            "candles": candles,
            "sma50": _points(sma(close, 50)),
            "sma200": _points(sma(close, 200)),
            "volume": volume,
            "markers": markers,
        },
    }


def factors_section(
    store: BarStore,
    settings: Settings,
    symbol: str,
    preferred: str | None = None,
    fetch_events: EventFetcher | None = None,
) -> dict | None:
    """Hisse sayfasındaki "Etkenler" bölümü (ayrı istekle yüklenir; olaylar ağdan gelebilir)."""
    if not SYMBOL_PATTERN.match(symbol):
        return None
    market = find_market(store, symbol, preferred)
    if market is None:
        return None
    benchmark = settings.market_config(market).benchmark
    result = explain(store, settings.data_dir, symbol, market, benchmark, fetch_events)
    if result is None:
        return None
    windows = list(result.attributions)
    exposures = {e.key: e for e in result.model.exposures} if result.model else {}
    rows = []
    if windows:
        for part in result.attributions[windows[0]].parts:
            exposure = exposures.get(part.key)
            sensitivity = ""
            if exposure is not None:
                kind = FACTORS[part.key].kind if part.key in FACTORS else "return"
                sensitivity = exposure_text(exposure.beta, kind)
            rows.append(
                {
                    "title": part.title,
                    "specific": part.key == SPECIFIC,
                    "parts": [
                        next(p.value for p in result.attributions[w].parts if p.key == part.key)
                        for w in windows
                    ],
                    "sensitivity": sensitivity,
                    "significant": exposure.significant if exposure else True,
                }
            )
    return {
        "exp": result,
        "windows": [(w, WINDOW_TITLES[w]) for w in windows],
        "rows": rows,
        "events": result.events[:12],
    }


# --- backtest raporları ---------------------------------------------------------------


def backtest_reports(reports_dir: Path) -> list[dict]:
    if not reports_dir.is_dir():
        return []
    files = [f for f in reports_dir.glob("*.html") if REPORT_PATTERN.match(f.name)]
    files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    return [
        {
            "name": f.name,
            "modified": datetime.fromtimestamp(f.stat().st_mtime),
            "size": f.stat().st_size,
        }
        for f in files
    ]


def report_file(reports_dir: Path, name: str) -> Path | None:
    """Rapor dosyasının yolu; ad geçersizse veya klasör dışına çıkıyorsa None."""
    if not REPORT_PATTERN.match(name):
        return None
    root = reports_dir.resolve()
    path = (root / name).resolve()
    if path.parent != root or not path.is_file():
        return None
    return path
