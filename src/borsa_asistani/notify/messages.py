"""Telegram mesajları (HTML biçiminde).

Buradaki fonksiyonlar yalnızca metin üretir; ağa çıkmaz, veritabanına yazmaz.
Bu sayede kolayca test edilir. Telegram'ın HTML kipinde yalnızca `<`, `>` ve `&`
kaçırılmalıdır; kullanıcıdan veya veriden gelen her metin `esc` ile geçer.
"""

import html
import math
from collections.abc import Iterable, Sequence
from datetime import date

import pandas as pd

from borsa_asistani.analysis.snapshot import snapshot
from borsa_asistani.backtest.report import num, pct
from borsa_asistani.core.markets import Market, spec
from borsa_asistani.portfolio.db import Event, Order, OrderSide, Portfolio, Trade
from borsa_asistani.portfolio.manager import SessionReport, equity_of
from borsa_asistani.portfolio.stats import portfolio_stats

#: Telegram'ın tek mesajda kabul ettiği en fazla karakter
MESSAGE_LIMIT = 4096

DISCLAIMER = "<i>Sanal cüzdan; yatırım tavsiyesi değildir.</i>"

HELP = f"""<b>Borsa Asistanı</b>
/portfoy — portföylerin değeri ve pozisyonları
/portfoy <i>ad</i> — tek portföy
/sinyaller — sonraki açılışta uygulanacak emirler
/hisse <i>KOD</i> — son fiyat, indikatörler, strateji durumu (ör. /hisse THYAO, /hisse AAPL)
/performans — portföy getirisi ve endeks (XU100, SPY) karşılaştırması
/yardim — bu mesaj

Her işlem günü akşamı günlük rapor gelir (ABD raporu gece, sessiz); stop ve bedelsiz gibi
olaylar ayrıca bildirilir.
{DISCLAIMER}"""


def esc(value: object) -> str:
    return html.escape(str(value), quote=False)


def day_text(day: date) -> str:
    return f"{day:%d.%m.%Y}"


def signed_pct(value: float | None, digits: int = 1) -> str:
    """Değişim için işaretli yüzde: +%1,2 / -%0,5."""
    text = pct(value, digits)
    if value is not None and math.isfinite(value) and value > 0:
        return f"+{text}"
    return text


def price_text(value: float) -> str:
    return num(value, 2)


def _side_icon(side: str) -> str:
    return "🟢" if side == OrderSide.BUY else "🔴"


def market_tag(market: Market | str) -> str:
    """Başlıklarda piyasa etiketi: BIST için boş (alışılmış görünüm), diğerlerinde " · ABD"."""
    return "" if Market(market) is Market.BIST else f" · {Market(market).value}"


def _planned_line(order: Order, currency: str) -> str:
    budget = (
        f" (~{num(order.budget)} {currency})"
        if order.side == OrderSide.BUY and order.budget
        else ""
    )
    return f"{_side_icon(order.side)} {esc(order.side)} <b>{esc(order.symbol)}</b>{budget}"


def _filled_line(order: Order, show_day: bool, unit: str = "lot") -> str:
    prefix = f"{order.fill_date:%d.%m} " if show_day and order.fill_date else ""
    return (
        f"{prefix}{_side_icon(order.side)} {esc(order.side)} <b>{esc(order.symbol)}</b> "
        f"{order.shares} {unit} @ {price_text(order.fill_price or 0.0)}"
    )


def _trade_line(trade: Trade, currency: str) -> str:
    icon = "✅" if trade.pnl >= 0 else "❌"
    return (
        f"{icon} <b>{esc(trade.symbol)}</b>: {num(trade.pnl)} {currency} "
        f"({signed_pct(trade.return_pct)}, {esc(trade.reason)})"
    )


# --- günlük rapor ve uyarılar ---------------------------------------------------


def daily_report(reports: Sequence[SessionReport]) -> list[str]:
    """`run_cycle()` sonucundan portföy başına bir rapor mesajı.

    Program birkaç gün çalışmadıysa bir portföy için birden çok gün işlenmiş
    olabilir; bunlar tek mesajda, dönem olarak özetlenir.
    """
    grouped: dict[str, list[SessionReport]] = {}
    for report in reports:
        grouped.setdefault(report.portfolio, []).append(report)
    return [_portfolio_report(items) for items in grouped.values()]


def _portfolio_report(reports: list[SessionReport]) -> str:
    first, last = reports[0], reports[-1]
    several = len(reports) > 1
    if several:
        period = f"{day_text(first.session)} – {day_text(last.session)} ({len(reports)} gün)"
    else:
        period = day_text(last.session)
    change = last.equity / first.previous_equity - 1 if first.previous_equity else None
    total = last.equity / last.initial_cash - 1 if last.initial_cash else None
    currency = last.currency
    lines = [
        f"📊 <b>{esc(last.portfolio)}</b>{market_tag(last.market)} · {period}",
        f"Değer: <b>{num(last.equity)} {currency}</b> "
        f"({'dönem' if several else 'günlük'} {signed_pct(change)} · toplam {signed_pct(total)})",
        f"Nakit: {num(last.cash)} {currency} · {last.positions} pozisyon",
    ]

    filled = [order for report in reports for order in report.filled]
    if filled:
        lines += ["", "<b>Gerçekleşen emirler</b>"]
        lines += [_filled_line(order, several, last.unit) for order in filled]
    closed = [trade for report in reports for trade in report.closed]
    if closed:
        lines += ["", "<b>Kapanan işlemler</b>"]
        lines += [_trade_line(trade, currency) for trade in closed]
    cancelled = [order for report in reports for order in report.cancelled]
    if cancelled:
        lines += ["", "<b>Uygulanamayan emirler</b>"]
        lines += [f"▫️ {esc(o.side)} {esc(o.symbol)}: {esc(o.note or 'iptal')}" for o in cancelled]
    lines += ["", "<b>Sonraki açılışta</b>"]
    if last.planned:
        lines += [_planned_line(order, currency) for order in last.planned]
    else:
        lines.append("Yeni emir yok.")
    return "\n".join(lines)


EVENT_ICONS = {"stop": "🛑", "bedelsiz": "ℹ️"}


def alerts(items: Iterable[tuple[str, Event]]) -> str | None:
    """(portföy adı, olay) çiftlerinden tek bir uyarı mesajı; olay yoksa None."""
    lines = [
        f"{EVENT_ICONS.get(event.kind, '⚠️')} <b>{esc(name)}</b> · {day_text(event.day)}\n"
        f"{esc(event.message)}"
        for name, event in items
    ]
    if not lines:
        return None
    return "⚠️ <b>Uyarılar</b>\n\n" + "\n\n".join(lines)


# --- komut yanıtları --------------------------------------------------------------


def portfolio_text(portfolio: Portfolio) -> str:
    equity = equity_of(portfolio)
    currency = portfolio.currency
    last = day_text(portfolio.last_session) if portfolio.last_session else "henüz işlenmedi"
    lines = [
        f"💼 <b>{esc(portfolio.name)}</b>{market_tag(portfolio.market)} · "
        f"{esc(portfolio.strategy)} · son gün {last}",
        f"Değer: <b>{num(equity)} {currency}</b> "
        f"({signed_pct(equity / portfolio.initial_cash - 1)})",
        f"Nakit: {num(portfolio.cash)} {currency} · {len(portfolio.positions)} pozisyon",
    ]
    if portfolio.positions:
        rows = []
        for p in sorted(portfolio.positions, key=lambda p: p.value, reverse=True):
            change = p.mark_price / p.entry_price - 1
            rows.append(f"{p.symbol:<6} {signed_pct(change):>7} {num(p.value):>9} {currency}")
        lines.append("<pre>" + esc("\n".join(rows)) + "</pre>")
    return "\n".join(lines)


def portfolios_text(portfolios: Sequence[Portfolio]) -> list[str]:
    if not portfolios:
        return ["Henüz portföy yok. Bilgisayarda: <code>borsa portfolio create</code>"]
    return [portfolio_text(p) for p in portfolios]


def signals_text(portfolios: Sequence[Portfolio]) -> str:
    if not portfolios:
        return "Henüz portföy yok."
    blocks = []
    for portfolio in portfolios:
        pending = portfolio.pending_orders
        header = f"📌 <b>{esc(portfolio.name)}</b>{market_tag(portfolio.market)}"
        if not pending:
            blocks.append(f"{header}: bekleyen emir yok.")
            continue
        planned = max(o.plan_date for o in pending)
        lines = [f"{header} · {day_text(planned)} kapanışına göre, sonraki açılışta:"]
        lines += [_planned_line(order, portfolio.currency) for order in pending]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def stock_text(
    symbol: str,
    bars: pd.DataFrame,
    sector: str | None = None,
    holdings: Sequence[tuple[str, float]] = (),
    market: Market = Market.BIST,
) -> str:
    """Bir hissenin son durumu. `holdings`: (portföy adı, alıştan bu yana değişim)."""
    if bars.empty:
        return f"<b>{esc(symbol)}</b> için kayıtlı veri yok."
    snap = snapshot(bars)

    def versus(level: float) -> str:
        if math.isnan(level):
            return "—"
        return f"{price_text(level)} ({'üstünde' if snap.close > level else 'altında'})"

    info = spec(market)
    title = f"📈 <b>{esc(symbol)}</b> · {esc(info.title)}" + (f" · {esc(sector)}" if sector else "")
    lines = [
        title,
        f"Son fiyat: <b>{price_text(snap.close)} {info.currency}</b> ({signed_pct(snap.change)}) "
        f"· {day_text(snap.day)}",
        f"SMA50: {versus(snap.sma50)}",
        f"SMA200: {versus(snap.sma200)}",
        f"RSI(14): {num(snap.rsi14, 1)} · RSI(2): {num(snap.rsi2, 1)}",
        f"ATR(14): {price_text(snap.atr14)} ({pct(snap.atr_pct)})"
        if not math.isnan(snap.atr14)
        else "ATR(14): —",
        f"Hacim / 20 gün ort.: {num(snap.volume_ratio, 2)}",
        "",
        "<b>Stratejiler</b>",
    ]
    for state in snap.strategies:
        mark = "✅ tut / al bölgesinde" if state.hold else "➖ dışarıda"
        lines.append(f"{esc(state.title)} ({state.name}): {mark}")
    if holdings:
        lines += ["", "<b>Portföylerde</b>"]
        lines += [f"{esc(name)}: alıştan bu yana {signed_pct(change)}" for name, change in holdings]
    return "\n".join(lines)


def performance_text(
    portfolio: Portfolio, benchmark: pd.DataFrame | None = None, benchmark_name: str = "XU100"
) -> str:
    header = (
        f"🏁 <b>{esc(portfolio.name)}</b>{market_tag(portfolio.market)} · {esc(portfolio.strategy)}"
    )
    if not portfolio.snapshots:
        return f"{header}\nHenüz işlenmiş gün yok."
    stats = portfolio_stats(portfolio, benchmark)
    lines = [
        header,
        f"Dönem: {day_text(stats.first)} – {day_text(stats.last)} ({stats.sessions} işlem günü)",
        f"Getiri: <b>{signed_pct(stats.total_return)}</b> "
        f"({num(stats.equity)} {portfolio.currency})",
    ]
    if stats.benchmark_return is not None:
        lines.append(f"{esc(benchmark_name)} aynı dönemde: {signed_pct(stats.benchmark_return)}")
        gap = stats.excess_return * 100
        lines.append(f"Fark: {'+' if gap > 0 else ''}{num(gap, 1)} puan")
    lines.append(f"En büyük düşüş: {pct(stats.max_drawdown)}")
    if stats.trades:
        lines.append(
            f"Kapanan işlem: {stats.trades} · kazanan {pct(stats.win_rate, 0)} · "
            f"gerçekleşen kâr/zarar {num(stats.realized_pnl)} {portfolio.currency}"
        )
    else:
        lines.append("Henüz kapanan işlem yok.")
    return "\n".join(lines)


# --- işletim ---------------------------------------------------------------------

#: Hata uyarısında gösterilecek en fazla karakter (ayrıntı loglarda)
ERROR_DETAIL_LIMIT = 600


def error_alert(message: str, error: str | None = None, suppressed: int = 0) -> str:
    """Programda hata olduğunda gönderilen uyarı."""
    lines = [f"❗ <b>Hata</b>: {esc(message[:ERROR_DETAIL_LIMIT])}"]
    if error:
        lines.append(f"<code>{esc(error[:ERROR_DETAIL_LIMIT])}</code>")
    if suppressed:
        lines.append(
            f"<i>Önceki uyarıdan bu yana {suppressed} hata daha oldu; ayrıntı loglarda.</i>"
        )
    return "\n".join(lines)


def startup_text(version: str, schedule: str) -> str:
    return f"🟢 <b>Borsa Asistanı</b> başladı · sürüm {esc(version)}\n{esc(schedule)}"


def backup_caption(name: str, size: int) -> str:
    return f"💾 Yedek: {esc(name)} ({size / 1024:.0f} KB)"


# --- bölme -----------------------------------------------------------------------


def split_message(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    """Uzun metni Telegram sınırına göre satır sonlarından böler.

    Önce boş satırlardan (paragraflar), gerekirse tek satırlardan bölünür; tek
    satır sınırdan uzunsa kesilir. `<pre>` gibi etiketler paragraf içinde
    kaldığı sürece bölünmez.
    """
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    current = ""
    for block in _pieces(text, limit):
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= limit:
            current = candidate
        else:
            parts.append(current)
            current = block
    if current:
        parts.append(current)
    return parts


def _pieces(text: str, limit: int) -> list[str]:
    pieces = []
    for paragraph in text.split("\n\n"):
        if len(paragraph) <= limit:
            pieces.append(paragraph)
            continue
        current = ""
        for line in paragraph.split("\n"):
            while len(line) > limit:
                if current:
                    pieces.append(current)
                    current = ""
                pieces.append(line[:limit])
                line = line[limit:]
            candidate = f"{current}\n{line}" if current else line
            if len(candidate) <= limit:
                current = candidate
            else:
                pieces.append(current)
                current = line
        if current:
            pieces.append(current)
    return pieces
