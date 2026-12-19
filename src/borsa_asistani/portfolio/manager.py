"""Sanal cüzdanın günlük döngüsü.

Her işlem günü için (backtest motoruyla aynı sırayla):
1. Bedelsiz/bölünme kontrolü: Kaynak geçmişi düzelttiyse pozisyonun lot ve
   fiyatları aynı oranla düzeltilir (aksi halde bedelsiz günü %50 zarar görünür).
2. Açılış: Önceki kapanışta planlanan emirler o günün açılış fiyatından
   gerçekleşir (önce satışlar, sonra alışlar). İşlem görmeyen veya kilitli
   hissedeki emir iptal edilir.
3. Gün içi: Stop seviyesine değen pozisyonlar satılır.
4. Kapanış: Pozisyonlar kapanış fiyatıyla değerlenir, portföy değeri kaydedilir,
   stratejinin sinyalleri ve risk kurallarıyla ertesi günün emirleri planlanır.

Program birkaç gün çalışmadıysa kaçırılan günler sırayla işlenir. Henüz verisi
inmemiş gün işlenmez. Nakit temettüler hesaba katılmaz (kaynak yalnızca
bölünme/bedelsiz düzeltmesi yapıyor).

Her portföy tek bir piyasada çalışır: o piyasanın hisseleri, işlem takvimi,
fiyat adımı ve para birimi kullanılır.

Öneri portföyleri (`Portfolio.recommendation`, bkz. `borsa_asistani.recommend`) aynı
döngüden geçer, iki farkla: alışlar yalnızca öneri anında planlananlardır (satılanın
yerine yenisi alınmaz) ve süre dolduğu günün kapanışında kalan pozisyonlar satılır.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from borsa_asistani.analysis.indicators import atr as atr_indicator
from borsa_asistani.backtest.report import num, pct
from borsa_asistani.core.clock import TradingCalendar
from borsa_asistani.core.logger import get_logger
from borsa_asistani.core.markets import STOCK_MARKETS, Market, spec
from borsa_asistani.portfolio.db import (
    Event,
    Order,
    OrderSide,
    OrderStatus,
    Portfolio,
    Position,
    Recommendation,
    Snapshot,
    Trade,
)
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.strategies import STRATEGIES, Strategy
from borsa_asistani.trading.execution import (
    Costs,
    buy_cost,
    buy_price,
    can_trade,
    sell_price,
    sell_proceeds,
    shares_for,
    stop_reference,
)
from borsa_asistani.trading.planning import Signal, plan_orders
from borsa_asistani.trading.risk import RiskConfig, stop_price

log = get_logger(__name__)

#: Bu orandan büyük fiyat farkı bedelsiz/bölünme düzeltmesi sayılır
SPLIT_TOLERANCE = 0.005


class PortfolioError(ValueError):
    pass


@dataclass
class SessionReport:
    """Bir işlem gününde portföyde olanlar (bildirim ve ekran çıktısı için)."""

    portfolio: str
    session: date
    filled: list[Order] = field(default_factory=list)
    cancelled: list[Order] = field(default_factory=list)
    closed: list[Trade] = field(default_factory=list)
    planned: list[Order] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    equity: float = 0.0
    cash: float = 0.0
    #: Bir önceki işlenen günün kapanış değeri (ilk günde başlangıç nakdi)
    previous_equity: float = 0.0
    initial_cash: float = 0.0
    positions: int = 0
    market: Market = Market.BIST
    #: Öneri portföyünde sürenin dolacağı gün (strateji portföylerinde None)
    due: date | None = None
    #: Önerinin süresi bu gün doldu ve portföy kapatıldı
    finished: bool = False

    @property
    def currency(self) -> str:
        return spec(self.market).currency

    @property
    def unit(self) -> str:
        return spec(self.market).unit


# --- oluşturma ve sorgulama -----------------------------------------------------


def create_portfolio(
    db: Session,
    name: str,
    strategy: str,
    initial_cash: float,
    risk: RiskConfig,
    commission_rate: float,
    slippage: float,
    strategy_params: dict | None = None,
    use_ticks: bool = True,
    market: Market = Market.BIST,
    commit: bool = True,
) -> Portfolio:
    """Yeni portföy. `commit=False`: çağıran aynı işlemde başka kayıtlar da ekleyecek."""
    if strategy not in STRATEGIES:
        raise PortfolioError(f"Bilinmeyen strateji: {strategy}")
    if initial_cash <= 0:
        raise PortfolioError("Başlangıç nakdi pozitif olmalı")
    if get_portfolio(db, name) is not None:
        raise PortfolioError(f"'{name}' adında bir portföy zaten var")
    STRATEGIES[strategy](**(strategy_params or {}))  # parametreler geçerli mi?
    try:
        market = spec(market).market
    except ValueError as exc:
        raise PortfolioError(str(exc)) from exc
    portfolio = Portfolio(
        name=name,
        market=market.value,
        strategy=strategy,
        strategy_params=strategy_params or {},
        risk=risk.to_dict(),
        initial_cash=initial_cash,
        cash=initial_cash,
        commission_rate=commission_rate,
        slippage=slippage,
        use_ticks=use_ticks,
    )
    db.add(portfolio)
    if commit:
        db.commit()
    else:
        db.flush()
    return portfolio


def get_portfolio(db: Session, name: str) -> Portfolio | None:
    return db.scalar(select(Portfolio).where(Portfolio.name == name))


def list_portfolios(
    db: Session, market: Market | None = None, include_recommendations: bool = False
) -> list[Portfolio]:
    """Strateji portföyleri (ada göre); `market` verilirse yalnızca o piyasanınkiler.

    `include_recommendations=True` ise arkasından, süresi dolmamış öneri portföyleri
    de gelir (eskiden yeniye).
    """
    query = select(Portfolio).where(~Portfolio.recommendation.has()).order_by(Portfolio.name)
    if market is not None:
        query = query.where(Portfolio.market == Market(market).value)
    portfolios = list(db.scalars(query))
    if include_recommendations:
        portfolios += [r.portfolio for r in list_recommendations(db, market, open_only=True)]
    return portfolios


def list_recommendations(
    db: Session, market: Market | None = None, open_only: bool = False
) -> list[Recommendation]:
    """Öneriler (eskiden yeniye); `open_only`: yalnızca süresi dolmamış olanlar."""
    query = select(Recommendation).join(Recommendation.portfolio).order_by(Recommendation.id)
    if market is not None:
        query = query.where(Portfolio.market == Market(market).value)
    if open_only:
        query = query.where(Recommendation.closed.is_(None))
    return list(db.scalars(query))


def active_markets(store: BarStore, db: Session) -> list[Market]:
    """Günlük döngünün işleyeceği piyasalar: BIST her zaman, diğerleri verisi/portföyü varsa."""
    markets = [Market.BIST]
    for market in STOCK_MARKETS[1:]:
        if store.symbols(market) or list_portfolios(db, market, include_recommendations=True):
            markets.append(market)
    return markets


def equity_of(portfolio: Portfolio) -> float:
    return portfolio.cash + sum(p.value for p in portfolio.positions)


def unnotified_events(db: Session) -> list[Event]:
    """Henüz bildirimi gönderilmemiş olaylar (eskiden yeniye)."""
    return list(db.scalars(select(Event).where(Event.notified.is_(False)).order_by(Event.id)))


# --- günlük döngü ---------------------------------------------------------------


class MarketData:
    """Bir çalıştırmada kullanılan fiyat ve sinyal tabloları (bir kez hesaplanır).

    `start` verilirse yalnızca o günden sonrası yüklenir (stratejinin geriye baktığı
    gün sayısından uzun olmalı).
    """

    def __init__(
        self,
        store: BarStore,
        market: Market,
        strategy: Strategy,
        risk: RiskConfig,
        start: date | None = None,
    ):
        self.bars: dict[str, pd.DataFrame] = {}
        self.signals: dict[str, pd.DataFrame] = {}
        self.atr: dict[str, pd.Series] = {}
        for symbol in store.symbols(market):
            bars = store.read(market, symbol, start=start)
            if bars.empty:
                continue
            self.bars[symbol] = bars.set_index("date")
            self.signals[symbol] = strategy.signals(bars).set_index("date")
            self.atr[symbol] = atr_indicator(bars, risk.atr_period).set_axis(bars["date"])
        dates = set()
        for bars in self.bars.values():
            dates.update(bars.index)
        self.dates = pd.DatetimeIndex(sorted(dates))

    def has_session(self, day: date) -> bool:
        return pd.Timestamp(day) in self.dates

    def bar(self, symbol: str, day: date) -> pd.Series | None:
        bars = self.bars.get(symbol)
        key = pd.Timestamp(day)
        if bars is None or key not in bars.index:
            return None
        return bars.loc[key]

    def close_on(self, symbol: str, day: date) -> float | None:
        bar = self.bar(symbol, day)
        return None if bar is None else float(bar["close"])

    def atr_on(self, symbol: str, day: date) -> float | None:
        series = self.atr.get(symbol)
        if series is None:
            return None
        upto = series.loc[: pd.Timestamp(day)].dropna()
        return None if upto.empty else float(upto.iloc[-1])

    def signal_on(self, symbol: str, day: date) -> Signal | None:
        frame = self.signals.get(symbol)
        if frame is None:
            return None
        upto = frame.loc[: pd.Timestamp(day)]
        if upto.empty:
            return None
        hold = bool(upto["hold"].iloc[-1])
        # Puan yalnızca o gün işlem gördüyse geçerli (yoksa alım adayı olmaz)
        key = pd.Timestamp(day)
        score = float(frame.at[key, "score"]) if key in frame.index else float("nan")
        return Signal(hold, score)


class MarketCache:
    """Art arda işlenen portföyler aynı tabloları kullanıyorsa yeniden hesaplanmasın.

    Aynı anda birçok öneri izlenebilir; hepsi aynı piyasa ve stratejiyi kullanır.
    Bellek büyümesin diye yalnızca son kullanılan tablo tutulur.
    """

    def __init__(self) -> None:
        self._key: tuple | None = None
        self._data: MarketData | None = None

    def get(
        self, store: BarStore, market: Market, strategy: Strategy, risk: RiskConfig
    ) -> MarketData:
        key = (store.root, market, strategy.name, repr(strategy), risk.atr_period)
        if self._data is None or key != self._key:
            self._data = None  # yenisi yüklenirken eskisi bellekte durmasın
            self._data = MarketData(store, market, strategy, risk)
            self._key = key
        return self._data


def _event(portfolio: Portfolio, day: date, kind: str, message: str, report: SessionReport):
    event = Event(day=day, kind=kind, message=message)
    portfolio.events.append(event)
    report.events.append(event)
    log.info("[%s] %s: %s", portfolio.name, day, message)


def _close(
    portfolio: Portfolio, position: Position, day: date, price: float, reason: str, costs: Costs
) -> Trade:
    proceeds = sell_proceeds(position.shares, price, costs)
    portfolio.cash += proceeds
    trade = Trade(
        symbol=position.symbol,
        entry_date=position.entry_date,
        entry_price=position.entry_price,
        exit_date=day,
        exit_price=price,
        shares=position.shares,
        cost=position.cost,
        proceeds=proceeds,
        pnl=proceeds - position.cost,
        return_pct=proceeds / position.cost - 1,
        reason=reason,
    )
    portfolio.trades.append(trade)
    portfolio.positions.remove(position)
    return trade


def _adjust_for_splits(portfolio: Portfolio, market: MarketData, day: date, report: SessionReport):
    for position in portfolio.positions:
        current = market.close_on(position.symbol, position.mark_date)
        if current is None or current <= 0:
            continue
        ratio = position.mark_price / current
        if abs(ratio - 1) <= SPLIT_TOLERANCE:
            continue
        old_shares = position.shares
        position.shares = round(position.shares * ratio)
        position.entry_price /= ratio
        position.mark_price = current
        if position.stop_price is not None:
            position.stop_price /= ratio
        _event(
            portfolio,
            day,
            "bedelsiz",
            f"{position.symbol}: fiyat geçmişi {ratio:.4g} oranında düzeltilmiş "
            f"(bedelsiz/bölünme); lot {old_shares} → {position.shares}",
            report,
        )


def _execute_orders(
    portfolio: Portfolio,
    market: MarketData,
    day: date,
    risk: RiskConfig,
    costs: Costs,
    report: SessionReport,
):
    pending = portfolio.pending_orders
    sells = [o for o in pending if o.side == OrderSide.SELL]
    buys = [o for o in pending if o.side == OrderSide.BUY]

    def cancel(order: Order, note: str) -> None:
        order.status, order.note = OrderStatus.CANCELLED, note
        report.cancelled.append(order)

    for order in sells:
        position = next((p for p in portfolio.positions if p.symbol == order.symbol), None)
        bar = market.bar(order.symbol, day)
        if position is None:
            cancel(order, "pozisyon yok")
            continue
        if bar is None or not can_trade(bar["open"], bar["high"], bar["low"]):
            cancel(order, "işlem görmedi veya kilitli; ertesi gün yeniden denenecek")
            continue
        price = sell_price(float(bar["open"]), costs)
        trade = _close(portfolio, position, day, price, order.reason, costs)
        order.status, order.fill_date, order.fill_price = OrderStatus.FILLED, day, price
        order.shares, order.commission = trade.shares, trade.shares * price * costs.commission_rate
        report.filled.append(order)
        report.closed.append(trade)

    for order in buys:
        bar = market.bar(order.symbol, day)
        if len(portfolio.positions) >= risk.max_positions:
            cancel(order, "boş pozisyon yeri yok")
            continue
        if any(p.symbol == order.symbol for p in portfolio.positions):
            cancel(order, "zaten elde")
            continue
        if bar is None or not can_trade(bar["open"], bar["high"], bar["low"]):
            cancel(order, "işlem görmedi veya kilitli")
            continue
        price = buy_price(float(bar["open"]), costs)
        shares = shares_for(order.budget or 0.0, portfolio.cash, price, costs)
        if shares < 1:
            cancel(order, "nakit yetersiz")
            continue
        cost = buy_cost(shares, price, costs)
        portfolio.cash -= cost
        portfolio.positions.append(
            Position(
                symbol=order.symbol,
                shares=shares,
                entry_date=day,
                entry_price=price,
                cost=cost,
                stop_price=stop_price(price, market.atr_on(order.symbol, order.plan_date), risk),
                mark_date=day,
                mark_price=float(bar["close"]),
            )
        )
        order.status, order.fill_date, order.fill_price = OrderStatus.FILLED, day, price
        order.shares, order.commission = shares, shares * price * costs.commission_rate
        report.filled.append(order)


def _check_stops(portfolio: Portfolio, market: MarketData, day: date, costs: Costs, report):
    for position in list(portfolio.positions):
        if position.stop_price is None:
            continue
        bar = market.bar(position.symbol, day)
        if bar is None or not can_trade(bar["open"], bar["high"], bar["low"]):
            continue
        ref = stop_reference(
            float(bar["open"]), float(bar["low"]), position.stop_price, position.entry_date == day
        )
        if ref is None:
            continue
        price = sell_price(ref, costs)
        trade = _close(portfolio, position, day, price, "stop", costs)
        portfolio.orders.append(
            Order(
                symbol=trade.symbol,
                side=OrderSide.SELL,
                reason="stop",
                plan_date=day,
                status=OrderStatus.FILLED,
                fill_date=day,
                fill_price=price,
                shares=trade.shares,
                commission=trade.shares * price * costs.commission_rate,
            )
        )
        report.closed.append(trade)
        _event(
            portfolio,
            day,
            "stop",
            f"{trade.symbol} stop ile satıldı: {price:.2f} {portfolio.currency}, "
            f"kâr/zarar {trade.pnl:,.0f} {portfolio.currency} ({trade.return_pct:+.1%})",
            report,
        )


def _blocked(
    portfolio: Portfolio, day: date, risk: RiskConfig, calendar: TradingCalendar
) -> set[str]:
    """Stop ile çıkılıp bekleme süresi dolmamış hisseler."""
    blocked = set()
    for trade in portfolio.trades:
        if trade.reason != "stop" or trade.exit_date is None:
            continue
        elapsed = len(calendar.trading_days(trade.exit_date, day)) - 1
        if elapsed < risk.cooldown_days:
            blocked.add(trade.symbol)
    return blocked


def _plan(
    portfolio: Portfolio,
    market: MarketData,
    day: date,
    risk: RiskConfig,
    sectors: Mapping[str, str],
    report: SessionReport,
):
    recommendation = portfolio.recommendation
    if recommendation is not None and day >= recommendation.due:
        # süre dolduğunda kilitli olduğu için satılamayanlar
        for position in portfolio.positions:
            order = Order(symbol=position.symbol, side=OrderSide.SELL, reason="süre", plan_date=day)
            portfolio.orders.append(order)
            report.planned.append(order)
        return
    signals = {}
    for symbol in market.bars:
        signal = market.signal_on(symbol, day)
        if signal is not None:
            signals[symbol] = signal
    held = [p.symbol for p in portfolio.positions]
    calendar = portfolio.market_spec.calendar
    blocked = _blocked(portfolio, day, risk, calendar)
    plan = plan_orders(held, signals, equity_of(portfolio), risk, sectors, blocked)
    # Satılamayan (kilitli) hissenin emri her gün yenilenir; uyarısı bir kez verilir
    already_selling = {o.symbol for o in portfolio.orders if o.side == OrderSide.SELL}
    for symbol in plan.sells:
        order = Order(symbol=symbol, side=OrderSide.SELL, reason="sinyal", plan_date=day)
        portfolio.orders.append(order)
        report.planned.append(order)
    if recommendation is not None:
        for symbol in plan.sells:
            if symbol in already_selling:
                continue
            _event(
                portfolio,
                day,
                "öneri",
                f"{symbol}: trend bozuldu, öneri portföyünde sonraki açılışta satılacak",
                report,
            )
        return  # önerinin listesi sabittir: satılanın yerine yenisi alınmaz
    for buy in plan.buys:
        order = Order(
            symbol=buy.symbol, side=OrderSide.BUY, reason="sinyal", plan_date=day, budget=buy.budget
        )
        portfolio.orders.append(order)
        report.planned.append(order)


def _close_recommendation(
    portfolio: Portfolio, market: MarketData, day: date, costs: Costs, report: SessionReport
) -> None:
    """Süresi dolan önerinin kalan pozisyonlarını satar; hepsi satıldıysa öneriyi kapatır.

    Satış günü baştan bellidir (fiyata bakılarak seçilmez); bu yüzden ertesi açılışı
    beklemeden, sürenin son kapanışından yapılır. O gün kilitli olan veya işlem
    görmeyen hisse satılamaz: `_plan` emrini verir, ilk işlem gördüğü açılışta satılır
    ve öneri o gün kapanır.
    """
    due = portfolio.recommendation.due
    for position in list(portfolio.positions) if day == due else []:
        bar = market.bar(position.symbol, day)
        if bar is None or not can_trade(bar["open"], bar["high"], bar["low"]):
            continue
        price = sell_price(float(bar["close"]), costs)
        trade = _close(portfolio, position, day, price, "süre", costs)
        order = Order(
            symbol=trade.symbol,
            side=OrderSide.SELL,
            reason="süre",
            plan_date=day,
            status=OrderStatus.FILLED,
            fill_date=day,
            fill_price=price,
            shares=trade.shares,
            commission=trade.shares * price * costs.commission_rate,
        )
        portfolio.orders.append(order)
        report.filled.append(order)
        report.closed.append(trade)
    if portfolio.positions:
        if day == due:
            names = ", ".join(p.symbol for p in portfolio.positions)
            message = f"süre doldu ama {names} kilitli; işlem gördüğü ilk açılışta satılacak"
            _event(portfolio, day, "öneri", message, report)
        return
    portfolio.recommendation.closed = day
    report.finished = True
    total = portfolio.cash / portfolio.initial_cash - 1
    _event(
        portfolio,
        day,
        "öneri",
        f"önerinin süresi doldu: {num(portfolio.initial_cash)} → {num(portfolio.cash)} "
        f"{portfolio.currency} ({'+' if total > 0 else ''}{pct(total)})",
        report,
    )


def _mark(portfolio: Portfolio, market: MarketData, day: date) -> None:
    """Pozisyonları o günün kapanışıyla değerler (işlem görmediyse fiyat değişmez)."""
    for position in portfolio.positions:
        close = market.close_on(position.symbol, day)
        if close is not None:
            position.mark_date, position.mark_price = day, close


def run_portfolio(
    db: Session,
    portfolio: Portfolio,
    store: BarStore,
    until: date,
    sectors: Mapping[str, str] | None = None,
    cache: MarketCache | None = None,
) -> list[SessionReport]:
    """Portföyü `until` gününe kadar (dahil) işler; işlenen her gün için rapor döner.

    `until` portföyün piyasasının günüdür (ör. `calendar.last_completed_session()`);
    `sectors` o piyasanın hisse -> sektör eşlemesidir. Birden çok portföy işlenecekse
    ortak bir `cache` verin: aynı piyasa ve stratejinin tabloları bir kez hesaplanır.
    """
    recommendation = portfolio.recommendation
    if recommendation is not None and recommendation.closed is not None:
        return []
    strategy = STRATEGIES[portfolio.strategy](**portfolio.strategy_params)
    risk = RiskConfig(**portfolio.risk)
    info = portfolio.market_spec
    costs = Costs(
        portfolio.commission_rate,
        portfolio.slippage,
        use_ticks=portfolio.use_ticks,
        market=info.market,
    )
    sectors = sectors or {}
    market = (cache or MarketCache()).get(store, info.market, strategy, risk)
    if market.dates.empty:
        raise PortfolioError(
            f"Depoda {info.market} fiyat verisi yok. Önce: borsa data update -m {info.market}"
        )

    if portfolio.last_session is None:
        # İlk çalıştırma: yalnızca son günün kapanışına göre emir planlanır
        available = market.dates[market.dates <= pd.Timestamp(until)]
        if available.empty:
            return []
        sessions = [available[-1].date()]
    else:
        sessions = info.calendar.trading_days(portfolio.last_session, until)[1:]

    reports = []
    previous = portfolio.snapshots[-1].equity if portfolio.snapshots else portfolio.initial_cash
    for day in sessions:
        if not market.has_session(day):
            log.warning("%s: %s için veri yok; işlem bu günde durdu", portfolio.name, day)
            break
        report = SessionReport(
            portfolio=portfolio.name,
            session=day,
            previous_equity=previous,
            initial_cash=portfolio.initial_cash,
            market=info.market,
            due=recommendation.due if recommendation is not None else None,
        )
        if portfolio.last_session is not None:
            _adjust_for_splits(portfolio, market, day, report)
            _execute_orders(portfolio, market, day, risk, costs, report)
            _check_stops(portfolio, market, day, costs, report)
        for order in portfolio.pending_orders:  # işlenmemiş eski emir kalmasın
            order.status, order.note = OrderStatus.CANCELLED, "süresi doldu"
        _mark(portfolio, market, day)
        if recommendation is not None and day >= recommendation.due:
            _close_recommendation(portfolio, market, day, costs, report)
        invested = sum(p.value for p in portfolio.positions)
        portfolio.snapshots.append(
            Snapshot(
                day=day,
                cash=portfolio.cash,
                invested=invested,
                equity=portfolio.cash + invested,
                positions=len(portfolio.positions),
            )
        )
        if not report.finished:
            _plan(portfolio, market, day, risk, sectors, report)
        if portfolio.first_session is None:
            portfolio.first_session = day
        portfolio.last_session = day
        report.equity, report.cash = portfolio.cash + invested, portfolio.cash
        report.positions = len(portfolio.positions)
        previous = report.equity
        db.commit()
        reports.append(report)
        if report.finished:
            break
    return reports
