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

from borsa_asistani.analysis.explain import Explanation
from borsa_asistani.analysis.factors import WINDOW_TITLES
from borsa_asistani.analysis.snapshot import snapshot
from borsa_asistani.backtest.report import num, pct
from borsa_asistani.core.markets import Market, spec
from borsa_asistani.data.factors import FACTORS
from borsa_asistani.forecast.features import HORIZON_TITLES, HORIZONS
from borsa_asistani.forecast.records import LiveAccuracy
from borsa_asistani.forecast.service import MarketModels
from borsa_asistani.portfolio.db import Event, Order, OrderSide, Portfolio, Prediction, Trade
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
/neden <i>KOD</i> [1g|1h|1a|3a] — hareketin ne kadarı piyasadan, sektörden, kurdan, ne kadarı
şirkete özel; dönemdeki KAP/bilanço olayları ve makro bağlam (ör. /neden THYAO 3a)
/tahmin — tahmin modellerinin durumu ve isabeti
/tahmin <i>KOD</i> — 1 hafta, 1 ay, 3 ay için endeksi geçme olasılığı ve getiri aralığı
(yalnızca başarı ölçütünü geçen modeller)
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


def macro_value_text(value) -> str:
    """Makro değer: "%36" / "%30,08"."""
    return "%" + f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def exposure_text(beta: float, kind: str) -> str:
    """Hassasiyet: "%1 → +%1,15" (faiz gibi düzey etkenlerinde "1 puan → -%3,2")."""
    if kind == "change":
        return f"1 puan → {signed_pct(beta, 2)}"
    return f"%1 → {signed_pct(beta / 100, 2)}"


def why_text(exp: Explanation, window: str = "1a") -> str:
    """`/neden` yanıtı: seçilen dönemde hareketin etkenlere ayrışması."""
    info = spec(exp.market)
    head = f"🔎 <b>{esc(exp.symbol)}</b> neden hareket etti?{market_tag(exp.market)}"
    if exp.sector:
        head += f" · {esc(exp.sector)}"
    lines = [head]
    att = exp.attributions.get(window)
    if att is None:
        lines.append(exp.note or f"{WINDOW_TITLES[window]} için yeterli veri yok.")
    else:
        span = f"{att.start:%d.%m}–{day_text(att.end)}, {att.days} işlem günü"
        lines.append(f"{WINDOW_TITLES[window].capitalize()} ({span})")
        lines.append(
            f"Değişim: <b>{signed_pct(att.total)}</b> · son fiyat "
            f"{price_text(exp.last_close)} {info.currency}"
        )
        width = max(len(p.title) for p in att.parts)
        rows = [f"{p.title:<{width}}  {signed_pct(p.value):>7}" for p in att.parts]
        lines.append("<pre>" + esc("\n".join(rows)) + "</pre>")
        top = max(att.parts, key=lambda p: abs(p.value))
        lines.append(f"En büyük pay: <b>{esc(top.title)}</b> ({signed_pct(top.value)})")
        others = [
            f"{WINDOW_TITLES[w]} {signed_pct(a.total)} (özel {signed_pct(a.specific)})"
            for w, a in exp.attributions.items()
            if w != window
        ]
        if others:
            lines.append("Diğer dönemler: " + " · ".join(others))

    model = exp.model
    if model is not None:
        lines += ["", f"<b>Hassasiyetler</b> (son {model.observations} işlem günü)"]
        shown = [e for e in model.exposures if e.significant]
        for exposure in shown:
            kind = FACTORS[exposure.key].kind if exposure.key in FACTORS else "return"
            lines.append(f"• {esc(exposure.title)}: {exposure_text(exposure.beta, kind)}")
        hidden = len(model.exposures) - len(shown)
        if hidden:
            lines.append(f"<i>{hidden} etkenin etkisi istatistiksel olarak anlamlı değil.</i>")
        lines.append(
            f"Açıklama gücü (R²): {pct(model.r_squared, 0)}. Günlük hareketlerin bu kadarı "
            "etkenlerle açıklanıyor, gerisi şirkete özel."
        )

    start = att.start if att is not None else None
    impacts = [i for i in exp.events if start is None or i.session >= start]
    important = [i for i in impacts if i.significant or i.event.kind == "bilanco"]
    rest = [i for i in impacts if i not in important]
    chosen = sorted((important + rest)[:8], key=lambda i: i.event.moment, reverse=True)
    if chosen:
        lines += ["", "<b>Olaylar</b>"]
        for impact in chosen:
            title = esc(impact.event.title)
            if impact.event.url:
                title = f'<a href="{html.escape(impact.event.url)}">{title}</a>'
            line = f"• {impact.session:%d.%m} {title}"
            if impact.abnormal is not None:
                mark = " ⚠️" if impact.significant else ""
                line += f" — olağandışı {signed_pct(impact.abnormal)}{mark}"
            lines.append(line)
        if len(impacts) > len(chosen):
            lines.append(f"<i>+{len(impacts) - len(chosen)} bildirim daha</i>")
    if exp.earnings is not None:
        e = exp.earnings
        lines.append(
            f"Bilanço günlerinde ortalama ±{pct(e.average)} olağandışı hareket "
            f"(sıradan gün ±{pct(e.normal)}; {e.count} bilanço)"
        )
    if exp.next_earnings is not None:
        lines.append(f"📅 Sonraki bilanço: {day_text(exp.next_earnings.moment.date())}")

    if exp.macro:
        lines += ["", "<b>Makro</b>"]
        for value in exp.macro:
            text = f"{esc(value.title)}: {macro_value_text(value.value)}"
            details = [f"{value.as_of:%m.%Y}" if value.monthly else day_text(value.as_of)]
            if value.previous is not None and value.previous != value.value:
                details.append(f"önceki {macro_value_text(value.previous)}")
            if value.note:
                details.append(esc(value.note))
            lines.append(f"• {text} ({', '.join(details)})")

    lines += [
        "",
        "<i>Geçmiş hareketin istatistiksel ayrıştırmasıdır; tahmin veya yatırım tavsiyesi "
        "değildir.</i>",
    ]
    return "\n".join(lines)


def _decimal(value: float, digits: int = 2) -> str:
    return f"{value:.{digits}f}".replace(".", ",")


def _rate(value: float) -> str:
    return pct(value, 0) if value is not None and math.isfinite(value) else "–"


def forecast_status_text(market: Market, models: MarketModels, live: Sequence[LiveAccuracy]) -> str:
    """Tahmin modellerinin deneme sonuçları ve canlı kayıttaki isabeti."""
    title = spec(market).title
    lines = [f"<b>Tahmin modelleri · {esc(title)}</b>"]
    if not models.evaluations:
        lines += [
            "Henüz model eğitilmedi. Sunucu her cumartesi eksik/eski modeli eğitir; "
            f"hemen eğitmek için: <code>borsa model train -m {market.value}</code>",
        ]
        return "\n".join(lines)
    first = next(iter(models.evaluations.values()))
    if models.trained_at is not None:
        lines.append(f"Son eğitim: {day_text(models.trained_at.date())}")
    lines += [
        f"Deneme: {esc(first.start)} – {esc(first.end)}, maliyetler sonrası, "
        "trend stratejisiyle kıyas (ölçüt: Sharpe daha yüksek ve en büyük düşüş daha kötü değil)",
        "<pre>",
        "Süre     Sharpe  Trend  Düşüş   Trend  Sonuç",
    ]
    for horizon in HORIZONS:
        ev = models.evaluations.get(horizon)
        if ev is None:
            continue
        verdict = "geçti" if models.approved(horizon) else "geçmedi"
        lines.append(
            f"{HORIZON_TITLES[horizon]:<8} {_decimal(ev.model.sharpe):>6} "
            f"{_decimal(ev.trend.sharpe):>6} {pct(ev.model.max_drawdown, 0):>6} "
            f"{pct(ev.trend.max_drawdown, 0):>6}  {verdict}"
        )
    lines.append("</pre>")
    ranks = " · ".join(
        f"{HORIZON_TITLES[h]} {_decimal(ev.accuracy.auc)}"
        for h, ev in models.evaluations.items()
        if math.isfinite(ev.accuracy.auc)
    )
    if ranks:
        lines.append(f"Sıralama gücü (AUC; 0,50 = yazı-tura): {ranks}")
    if not any(models.approved(h) for h in models.evaluations):
        lines.append(
            "Ölçütü geçen model yok: tahminler öneri ve uyarılarda <b>kullanılmıyor</b>, "
            "yalnızca isabetleri ölçülmek için kaydediliyor."
        )
    elif not all(models.approved(h) for h in models.evaluations):
        lines.append("Ölçütü geçmeyen süreler kullanılmıyor; tahminleri yalnızca ölçüm için.")
    lines += ["", "<b>Canlı kayıt</b> (modelin görmediği günler)"]
    if not live:
        lines.append("Henüz kayıtlı tahmin yok.")
    for item in live:
        name = HORIZON_TITLES[item.horizon]
        if item.scored == 0:
            lines.append(f"• {name}: {item.pending} tahmin, süresi dolan yok")
            continue
        lines.append(
            f"• {name}: {item.scored} sonuçlandı, {item.pending} bekliyor · "
            f"olasılık %50 üstüyken endeksi geçme {_rate(item.hit_rate)} "
            f"(tümünde {_rate(item.base_rate)}) · aralık tuttu {_rate(item.coverage)}"
        )
    return "\n".join(lines)


def forecast_text(
    symbol: str, market: Market, items: Sequence[Prediction], models: MarketModels
) -> str:
    """Bir hissenin son tahminleri; ölçütü geçmeyen sürelerde değer gösterilmez."""
    if not items:
        return (
            f"<b>{esc(symbol)}</b> için kayıtlı tahmin yok "
            "(modeller henüz eğitilmemiş ya da hisse bugün değerlendirmeye girmemiş olabilir)."
        )
    by_horizon = {item.horizon: item for item in items}
    day = max(item.day for item in items)
    lines = [
        f"<b>{esc(symbol)} · tahmin</b>{market_tag(market)}",
        f"{day_text(day)} kapanışına göre",
        "",
    ]
    for horizon in HORIZONS:
        item = by_horizon.get(horizon)
        name = HORIZON_TITLES[horizon]
        if item is None:
            continue
        if not models.approved(horizon):
            ev = models.evaluations.get(horizon)
            detail = (
                f" (Sharpe {_decimal(ev.model.sharpe)}, trend {_decimal(ev.trend.sharpe)})"
                if ev
                else ""
            )
            lines.append(f"• {name}: model ölçütü geçmedi{detail}; tahmin gösterilmiyor")
            continue
        lines.append(
            f"• {name}: endeksi geçme olasılığı <b>{pct(item.probability, 0)}</b> · "
            f"getiri {signed_pct(item.low)} … {signed_pct(item.high)} "
            f"(orta {signed_pct(item.mid)})"
        )
    if any(models.approved(item.horizon) for item in items):
        lines += [
            "",
            "<i>Aralık: 10 durumdan 8'inde getirinin kaldığı bant. Geçmiş verinin "
            "istatistiğidir; yatırım tavsiyesi değildir.</i>",
        ]
    else:
        lines += ["", "Modellerin deneme sonuçları ve isabeti: /tahmin"]
    return "\n".join(lines)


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
