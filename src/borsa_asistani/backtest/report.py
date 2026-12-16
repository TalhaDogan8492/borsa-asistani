"""Backtest sonucundan tek dosyalık, çevrimdışı açılan HTML rapor.

Grafikler sayfanın içindeki küçük bir betikle SVG olarak çizilir; dış kütüphane
veya internet bağlantısı gerekmez. Açık ve koyu temayı destekler.
"""

import html
import json
import math
from datetime import datetime
from pathlib import Path

import pandas as pd

from borsa_asistani import __version__
from borsa_asistani.backtest.engine import BacktestResult
from borsa_asistani.backtest.metrics import Report, drawdown, summarize
from borsa_asistani.core.markets import spec


def pct(value: float, digits: int = 1) -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return "—"
    text = f"{abs(value) * 100:,.{digits}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{'-' if value < 0 else ''}%{text}"


def num(value: float, digits: int = 0) -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return "∞" if value == math.inf else "—"
    text = f"{value:,.{digits}f}"
    return text.replace(",", "X").replace(".", ",").replace("X", ".")


def yearly_returns(series: pd.Series) -> dict[int, float]:
    """Takvim yılı bazında getiri (ilk yıl, dönemin başından itibaren)."""
    result = {}
    previous = series.iloc[0]
    for year, values in series.groupby(series.index.year):
        result[int(year)] = float(values.iloc[-1] / previous - 1)
        previous = values.iloc[-1]
    return result


def _esc(value: object) -> str:
    return html.escape(str(value))


def _tile(label: str, value: str, sub: str = "") -> str:
    sub_html = f'<div class="tile-sub">{_esc(sub)}</div>' if sub else ""
    return (
        f'<div class="tile"><div class="tile-label">{_esc(label)}</div>'
        f'<div class="tile-value">{_esc(value)}</div>{sub_html}</div>'
    )


def _tiles(report: Report, bench_name: str) -> str:
    s, b, t = report.strategy, report.benchmark, report.trades

    def vs(value: float) -> str:
        return f"{bench_name}: {value}" if b else ""

    return "".join(
        [
            _tile("Toplam getiri", pct(s.total_return), vs(pct(b.total_return)) if b else ""),
            _tile("Yıllık getiri (CAGR)", pct(s.cagr), vs(pct(b.cagr)) if b else ""),
            _tile("En büyük düşüş", pct(s.max_drawdown), vs(pct(b.max_drawdown)) if b else ""),
            _tile("Sharpe (rf = 0)", num(s.sharpe, 2), vs(num(b.sharpe, 2)) if b else ""),
            _tile("İşlem sayısı", num(t.count), f"Kazanma oranı {pct(t.win_rate, 0)}"),
            _tile("Ortalama yatırım oranı", pct(report.exposure, 0), ""),
        ]
    )


def _metrics_table(report: Report, bench_name: str, currency: str) -> str:
    s, b = report.strategy, report.benchmark
    rows = [
        ("Toplam getiri", pct(s.total_return), pct(b.total_return) if b else "—"),
        ("Yıllık getiri (CAGR)", pct(s.cagr), pct(b.cagr) if b else "—"),
        ("En büyük düşüş", pct(s.max_drawdown), pct(b.max_drawdown) if b else "—"),
        ("Yıllık oynaklık", pct(s.volatility), pct(b.volatility) if b else "—"),
        ("Sharpe (rf = 0)", num(s.sharpe, 2), num(b.sharpe, 2) if b else "—"),
    ]
    t = report.trades
    trade_rows = [
        ("Kapanan işlem", num(t.count)),
        ("Açık pozisyon", num(t.open_count)),
        ("Kazanma oranı", pct(t.win_rate, 0)),
        ("Ortalama kazanç", f"{num(t.avg_win)} {currency}"),
        ("Ortalama kayıp", f"{num(t.avg_loss)} {currency}"),
        ("Kâr faktörü", num(t.profit_factor, 2)),
        ("Ortalama tutma süresi", f"{num(t.avg_days, 1)} gün"),
    ]
    head = f"<tr><th>Ölçüt</th><th>Strateji</th><th>{_esc(bench_name)}</th></tr>"
    body = "".join(
        f"<tr><td>{_esc(a)}</td><td>{_esc(x)}</td><td>{_esc(y)}</td></tr>" for a, x, y in rows
    )
    trade_body = "".join(f"<tr><td>{_esc(a)}</td><td>{_esc(x)}</td></tr>" for a, x in trade_rows)
    return (
        f'<div class="tables"><table><thead>{head}</thead><tbody>{body}</tbody></table>'
        f"<table><thead><tr><th>İşlemler</th><th></th></tr></thead>"
        f"<tbody>{trade_body}</tbody></table></div>"
    )


def _yearly_table(result: BacktestResult) -> str:
    strat = yearly_returns(result.equity)
    bench = yearly_returns(result.benchmark) if result.benchmark is not None else {}
    rows = "".join(
        f"<tr><td>{year}</td><td>{pct(value)}</td><td>{pct(bench[year]) if year in bench else '—'}</td>"
        f"<td>{pct(value - bench[year]) if year in bench else '—'}</td></tr>"
        for year, value in strat.items()
    )
    return (
        "<table><thead><tr><th>Yıl</th><th>Strateji</th>"
        f"<th>{_esc(result.benchmark_name or 'Endeks')}</th><th>Fark</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
    )


def _trades_table(result: BacktestResult, limit: int = 300) -> str:
    trades = sorted(result.trades, key=lambda t: t.entry_date, reverse=True)[:limit]
    rows = "".join(
        "<tr>"
        f"<td>{_esc(t.symbol)}</td><td>{t.entry_date}</td><td>{num(t.entry_price, 2)}</td>"
        f"<td>{t.exit_date or 'açık'}</td><td>{num(t.exit_price, 2)}</td>"
        f"<td>{num(t.shares)}</td><td>{t.days}</td><td>{_esc(t.reason or '')}</td>"
        f'<td class="{"pos" if t.pnl > 0 else "neg"}">{num(t.pnl)}</td>'
        f"<td>{pct(t.return_pct)}</td>"
        "</tr>"
        for t in trades
    )
    note = (
        f"<p class='note'>Son {limit} işlem gösteriliyor (toplam {len(result.trades)}).</p>"
        if len(result.trades) > limit
        else ""
    )
    cfg = result.config
    return (
        "<table class='trades'><thead><tr><th>Hisse</th><th>Alış</th><th>Alış fiyatı</th>"
        f"<th>Satış</th><th>Satış fiyatı</th><th>{cfg.unit.capitalize()}</th><th>Gün</th>"
        f"<th>Neden</th><th>Kâr/zarar ({cfg.currency})</th>"
        f"<th>Getiri</th></tr></thead><tbody>{rows}</tbody></table>{note}"
    )


def _chart_data(result: BacktestResult) -> str:
    equity = result.equity
    series = [{"name": "Strateji", "slot": 1, "values": [round(v, 2) for v in equity]}]
    dd = [{"name": "Strateji", "slot": 1, "values": [round(v, 4) for v in drawdown(equity)]}]
    if result.benchmark is not None:
        bench = result.benchmark.reindex(equity.index).ffill().bfill()
        name = result.benchmark_name or "Endeks"
        series.append({"name": name, "slot": 2, "values": [round(v, 2) for v in bench]})
        dd.append({"name": name, "slot": 2, "values": [round(v, 4) for v in drawdown(bench)]})
    payload = {
        "dates": [d.strftime("%Y-%m-%d") for d in equity.index],
        "equity": series,
        "drawdown": dd,
        "currency": result.config.currency,
    }
    # </script> kaçışı: veri asla betik etiketini kapatamasın
    return json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")


_CSS = """
.viz-root{color-scheme:light;--surface-1:#fff;--page:#f9f9f9;--text-primary:#191919;
--text-secondary:#666;--grid:#e7e7e7;--axis:#c2c2c2;--border:rgba(11,11,11,.10);
--series-1:#257de0;--series-2:#f47230;--good:#006c10;--bad:#dc3c3d}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) .viz-root{
color-scheme:dark;--surface-1:#191919;--page:#0b0b0b;--text-primary:#efefef;--text-secondary:#9c9c9c;
--grid:#303030;--axis:#474747;--border:rgba(255,255,255,.10);--series-1:#338ced;--series-2:#e76624;
--good:#53c556;--bad:#eb6263}}
:root[data-theme="dark"] .viz-root{color-scheme:dark;--surface-1:#191919;--page:#0b0b0b;
--text-primary:#efefef;--text-secondary:#9c9c9c;--grid:#303030;--axis:#474747;
--border:rgba(255,255,255,.10);--series-1:#338ced;--series-2:#e76624;--good:#53c556;--bad:#eb6263}
*{box-sizing:border-box}
body{margin:0}
.viz-root{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--page);
color:var(--text-primary);padding:24px;min-height:100vh}
.wrap{max-width:1100px;margin:0 auto}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px}
.subtitle,.note{color:var(--text-secondary);font-size:13px;margin:0 0 4px;line-height:1.5}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin:20px 0}
.tile,.card{background:var(--surface-1);border:1px solid var(--border);border-radius:10px;padding:14px 16px}
.tile-label{font-size:12px;color:var(--text-secondary)}
.tile-value{font-size:24px;font-weight:600;margin-top:4px}
.tile-sub{font-size:12px;color:var(--text-secondary);margin-top:2px}
.card{margin-bottom:16px;position:relative}
.card-title{font-size:14px;font-weight:600;margin:0 0 2px}
.legend{display:flex;gap:16px;font-size:12px;color:var(--text-secondary);margin:6px 0 4px}
.legend span{display:inline-flex;align-items:center;gap:6px}
.legend i{display:inline-block;width:14px;height:2px;border-radius:1px}
svg{display:block;width:100%;overflow:visible}
svg text{font-size:11px;fill:var(--text-secondary);font-variant-numeric:tabular-nums}
.tooltip{position:absolute;pointer-events:none;background:var(--surface-1);border:1px solid var(--border);
border-radius:8px;padding:8px 10px;font-size:12px;box-shadow:0 4px 12px rgba(0,0,0,.12);display:none;
white-space:nowrap;z-index:2}
.tooltip .t-date{color:var(--text-secondary);margin-bottom:4px}
.tooltip .t-row{display:flex;align-items:center;gap:8px}
.tooltip .t-row b{font-variant-numeric:tabular-nums}
.tooltip .t-row i{display:inline-block;width:12px;height:2px;border-radius:1px}
.tooltip .t-row span{color:var(--text-secondary)}
.tables{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:16px}
table{border-collapse:collapse;width:100%;font-size:13px;background:var(--surface-1);
border:1px solid var(--border);border-radius:10px;overflow:hidden}
th,td{padding:6px 10px;text-align:right;border-bottom:1px solid var(--grid);
font-variant-numeric:tabular-nums}
th:first-child,td:first-child{text-align:left}
th{color:var(--text-secondary);font-weight:500}
.scroll{max-height:420px;overflow:auto;border-radius:10px}
.trades th,.trades td{white-space:nowrap}
td.pos{color:var(--good)}td.neg{color:var(--bad)}
"""

_JS = r"""
(() => {
const data = JSON.parse(document.getElementById('chart-data').textContent);
const NS = 'http://www.w3.org/2000/svg';
const nf0 = new Intl.NumberFormat('tr-TR', {maximumFractionDigits: 0});
const pctf = v => (v < 0 ? '-' : '') + '%' + new Intl.NumberFormat('tr-TR',
  {minimumFractionDigits: 1, maximumFractionDigits: 1}).format(Math.abs(v * 100));
const el = (tag, attrs, parent) => { const n = document.createElementNS(NS, tag);
  for (const k in attrs) n.setAttribute(k, attrs[k]); if (parent) parent.appendChild(n); return n; };
const dates = data.dates.map(d => new Date(d + 'T00:00:00'));

function niceLogTicks(lo, hi) {
  const ticks = []; const steps = [1, 2, 5];
  for (let e = Math.floor(Math.log10(lo)); e <= Math.ceil(Math.log10(hi)); e++)
    for (const s of steps) { const v = s * 10 ** e; if (v >= lo && v <= hi) ticks.push(v); }
  return ticks.length >= 2 ? ticks : [lo, hi];
}
function niceTicks(lo, hi, n) {
  const span = hi - lo || 1; const raw = span / n; const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => span / s <= n);
  const out = []; for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-12; v += step) out.push(+v.toFixed(10));
  return out;
}

function lineChart(id, series, opts) {
  const host = document.getElementById(id);
  const card = host.parentElement;
  const tip = card.querySelector('.tooltip');
  const W = host.clientWidth || 800, H = opts.height, m = {t: 10, r: 110, b: 24, l: 64};
  const iw = W - m.l - m.r, ih = H - m.t - m.b;
  host.textContent = '';
  const svg = el('svg', {viewBox: `0 0 ${W} ${H}`, height: H, role: 'img', 'aria-label': opts.label}, host);
  const all = series.flatMap(s => s.values).filter(v => v != null && isFinite(v));
  let lo = Math.min(...all), hi = Math.max(...all);
  if (opts.zeroTop) hi = 0;
  const log = opts.log && lo > 0;
  const fy = log ? v => Math.log(v) : v => v;
  if (!log) { const pad = (hi - lo) * 0.05 || 1; lo -= pad; if (!opts.zeroTop) hi += pad; }
  const y0 = fy(lo), y1 = fy(hi);
  const X = i => m.l + (dates.length < 2 ? 0 : i / (dates.length - 1) * iw);
  const Y = v => m.t + ih - (fy(v) - y0) / (y1 - y0 || 1) * ih;
  const ticks = log ? niceLogTicks(lo, hi) : niceTicks(lo, hi, 5);
  for (const t of ticks) {
    el('line', {x1: m.l, x2: m.l + iw, y1: Y(t), y2: Y(t), stroke: 'var(--grid)', 'stroke-width': 1}, svg);
    const tx = el('text', {x: m.l - 8, y: Y(t) + 4, 'text-anchor': 'end'}, svg);
    tx.textContent = opts.fmt(t);
  }
  el('line', {x1: m.l, x2: m.l + iw, y1: m.t + ih, y2: m.t + ih, stroke: 'var(--axis)', 'stroke-width': 1}, svg);
  const years = [...new Set(dates.map(d => d.getFullYear()))];
  const every = Math.max(1, Math.ceil(years.length / Math.max(2, Math.floor(iw / 70))));
  years.forEach((yr, k) => {
    if (k % every) return;
    const i = dates.findIndex(d => d.getFullYear() === yr);
    if (i <= 0 && k > 0) return;
    const tx = el('text', {x: X(i), y: H - 6, 'text-anchor': 'middle'}, svg); tx.textContent = yr;
  });
  const labels = [];
  for (const s of series) {
    const color = `var(--series-${s.slot})`;
    let d = ''; s.values.forEach((v, i) => { d += (i ? 'L' : 'M') + X(i).toFixed(1) + ' ' + Y(v).toFixed(1); });
    el('path', {d, fill: 'none', stroke: color, 'stroke-width': 2, 'stroke-linejoin': 'round'}, svg);
    const last = s.values.length - 1;
    labels.push({y: Y(s.values[last]), text: s.name + '  ' + opts.fmt(s.values[last])});
  }
  labels.sort((a, b) => a.y - b.y);
  for (let k = 1; k < labels.length; k++) if (labels[k].y - labels[k - 1].y < 14) labels[k].y = labels[k - 1].y + 14;
  for (const lb of labels) {
    const tx = el('text', {x: m.l + iw + 8, y: lb.y + 4}, svg); tx.textContent = lb.text;
    tx.style.fill = 'var(--text-primary)';
  }
  const cross = el('line', {y1: m.t, y2: m.t + ih, stroke: 'var(--axis)', 'stroke-width': 1, visibility: 'hidden'}, svg);
  const dots = series.map(s => el('circle', {r: 4, fill: `var(--series-${s.slot})`, stroke: 'var(--surface-1)',
    'stroke-width': 2, visibility: 'hidden'}, svg));
  const hit = el('rect', {x: m.l, y: m.t, width: iw, height: ih, fill: 'transparent', tabindex: 0}, svg);
  const show = i => {
    cross.setAttribute('x1', X(i)); cross.setAttribute('x2', X(i)); cross.setAttribute('visibility', 'visible');
    series.forEach((s, k) => { dots[k].setAttribute('cx', X(i)); dots[k].setAttribute('cy', Y(s.values[i]));
      dots[k].setAttribute('visibility', 'visible'); });
    tip.textContent = '';
    const head = document.createElement('div'); head.className = 't-date';
    head.textContent = dates[i].toLocaleDateString('tr-TR', {day: 'numeric', month: 'long', year: 'numeric'});
    tip.appendChild(head);
    for (const s of series) {
      const row = document.createElement('div'); row.className = 't-row';
      const key = document.createElement('i'); key.style.background = `var(--series-${s.slot})`;
      const val = document.createElement('b'); val.textContent = opts.fmt(s.values[i]);
      const name = document.createElement('span'); name.textContent = s.name;
      row.append(key, val, name); tip.appendChild(row);
    }
    tip.style.display = 'block';
    const scale = host.getBoundingClientRect().width / W;
    let left = host.offsetLeft + X(i) * scale + 12;
    if (left + tip.offsetWidth > card.clientWidth) left = host.offsetLeft + X(i) * scale - tip.offsetWidth - 12;
    tip.style.left = left + 'px'; tip.style.top = (host.offsetTop + m.t) + 'px';
  };
  const hide = () => { tip.style.display = 'none'; cross.setAttribute('visibility', 'hidden');
    dots.forEach(d => d.setAttribute('visibility', 'hidden')); };
  let cur = dates.length - 1;
  hit.addEventListener('pointermove', e => {
    const p = svg.createSVGPoint(); p.x = e.clientX; p.y = e.clientY;
    const loc = p.matrixTransform(svg.getScreenCTM().inverse());
    cur = Math.max(0, Math.min(dates.length - 1, Math.round((loc.x - m.l) / iw * (dates.length - 1))));
    show(cur);
  });
  hit.addEventListener('pointerleave', hide);
  hit.addEventListener('focus', () => show(cur));
  hit.addEventListener('blur', hide);
  hit.addEventListener('keydown', e => {
    if (e.key === 'ArrowLeft') cur = Math.max(0, cur - 1);
    else if (e.key === 'ArrowRight') cur = Math.min(dates.length - 1, cur + 1);
    else return;
    e.preventDefault(); show(cur);
  });
}

const render = () => {
  lineChart('equity-chart', data.equity, {height: 340, log: true, fmt: v => nf0.format(v) + ' ' + data.currency,
    label: 'Portföy değeri ve endeks, logaritmik ölçek'});
  lineChart('dd-chart', data.drawdown, {height: 200, zeroTop: true, fmt: pctf,
    label: 'Zirveden düşüş'});
};
render();
let timer; window.addEventListener('resize', () => { clearTimeout(timer); timer = setTimeout(render, 150); });
})();
"""


def _legend(result: BacktestResult) -> str:
    items = ['<span><i style="background:var(--series-1)"></i>Strateji</span>']
    if result.benchmark is not None:
        name = _esc(result.benchmark_name or "Endeks")
        items.append(f'<span><i style="background:var(--series-2)"></i>{name}</span>')
    return f'<div class="legend">{"".join(items)}</div>'


def _entry_note(result: BacktestResult) -> str:
    if not result.entry_limited:
        return ""
    return (
        f" Endekse dönem içinde giren {result.entry_limited} hisse, giriş gününden önce "
        "alınmadı; yine de çoğu güçlü yükselişten sonra endekse girdiği için sonuçlar "
        "iyimser kalabilir."
    )


def _risk_text(cfg) -> str:
    risk = cfg.risk
    parts = [f"en fazla {risk.max_positions} pozisyon"]
    parts.append(f"stop {num(risk.stop_atr, 1)}×ATR" if risk.stop_atr else "stop yok")
    if risk.max_per_sector:
        parts.append(f"sektör başına en fazla {risk.max_per_sector}")
    return " · ".join(parts)


def render_html(result: BacktestResult, title: str | None = None) -> str:
    report = summarize(result)
    cfg = result.config
    params = ", ".join(f"{k}={v}" for k, v in result.params.items())
    title = title or f"Backtest: {result.strategy}"
    legend = _legend(result)
    market = spec(cfg.market)
    bench_name = result.benchmark_name or "Endeks"
    return f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)}</title>
<style>{_CSS}</style>
</head>
<body>
<div class="viz-root"><div class="wrap">
<h1>{_esc(title)}</h1>
<p class="subtitle">{report.start} – {report.end} · {len(result.symbols)} hisse ·
parametreler: {_esc(params)}</p>
<p class="subtitle">{_esc(market.title)} · başlangıç {num(cfg.initial_cash)} {cfg.currency} ·
{_esc(_risk_text(cfg))} ·
komisyon {pct(cfg.commission_rate, 2)} · kayma {pct(cfg.slippage, 2)} · işlemler sinyalin ertesi
günü açılışta</p>
<div class="tiles">{_tiles(report, bench_name)}</div>

<div class="card">
<div class="card-title">Portföy değeri ({cfg.currency}, logaritmik ölçek)</div>
{legend}
<div id="equity-chart"></div><div class="tooltip" role="status"></div>
</div>
<div class="card">
<div class="card-title">Zirveden düşüş</div>
{legend}
<div id="dd-chart"></div><div class="tooltip" role="status"></div>
</div>

<h2>Özet</h2>
{_metrics_table(report, bench_name, cfg.currency)}
<h2>Yıllık getiriler</h2>
{_yearly_table(result)}
<h2>İşlemler</h2>
<div class="scroll">{_trades_table(result)}</div>

<h2>Uyarılar</h2>
<p class="note">Geçmiş performans gelecekteki sonuçları garanti etmez; bu rapor yatırım tavsiyesi
değildir. Hisse evreni bugünkü endeks bileşenlerinden oluştuğu için sonuçlar hayatta kalma
yanlılığı içerir (geçmişte endeksten çıkan veya batan şirketler yok).{_entry_note(result)} Fiyatlar bölünme/bedelsiz
için düzeltilmiştir, temettüler (kıyaslamada da) dahil değildir. Sharpe oranında risksiz faiz 0 alınmıştır.</p>
<p class="note">borsa-asistani {__version__} · oluşturulma {datetime.now():%Y-%m-%d %H:%M}</p>
</div></div>
<script type="application/json" id="chart-data">{_chart_data(result)}</script>
<script>{_JS}</script>
</body>
</html>
"""


def write_report(result: BacktestResult, path: Path, title: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_html(result, title), encoding="utf-8")
    return path
