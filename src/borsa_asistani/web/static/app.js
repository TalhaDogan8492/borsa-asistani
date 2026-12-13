// Borsa Asistanı web paneli: grafikler (Lightweight Charts), tablo süzme ve sıralama.
// Sayfada satır içi betik yok; grafik verisi <script type="application/json"> içinde gelir.
(() => {
  "use strict";

  const nf0 = new Intl.NumberFormat("tr-TR", { maximumFractionDigits: 0 });
  const nf2 = new Intl.NumberFormat("tr-TR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const nfc = new Intl.NumberFormat("tr-TR", { notation: "compact", maximumFractionDigits: 1 });
  const nf1 = new Intl.NumberFormat("tr-TR", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  const pct = (v) => (v > 0 ? "+" : v < 0 ? "-" : "") + "%" + nf1.format(Math.abs(v));

  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const palette = () => ({
    surface: css("--surface"), text: css("--muted"), grid: css("--grid"), axis: css("--axis"),
    series: [css("--series-1"), css("--series-2"), css("--series-3"), css("--series-4")],
    bench: css("--bench"), good: css("--good"), bad: css("--bad"),
  });

  function baseChart(el, colors) {
    const LC = window.LightweightCharts;
    return LC.createChart(el, {
      autoSize: true,
      layout: {
        background: { type: "solid", color: colors.surface },
        textColor: colors.text,
        fontFamily: getComputedStyle(document.body).fontFamily,
        panes: { separatorColor: colors.grid },
      },
      grid: { vertLines: { color: colors.grid }, horzLines: { color: colors.grid } },
      rightPriceScale: { borderColor: colors.axis },
      timeScale: { borderColor: colors.axis, rightOffset: 3 },
      crosshair: { mode: LC.CrosshairMode.Normal },
      localization: { locale: "tr-TR", dateFormat: "dd.MM.yyyy" },
    });
  }

  function legend(id, items) {
    const box = document.querySelector(`[data-legend-for="${id}"]`);
    if (!box) return;
    box.replaceChildren(...items.map(([name, color]) => {
      const span = document.createElement("span");
      const swatch = document.createElement("i");
      swatch.style.background = color;
      span.append(swatch, document.createTextNode(name));
      return span;
    }));
  }

  // Portföy getirisi (%) veya değeri (TL) ve kıyaslama endeksi
  function lineChart(el, id, data, colors) {
    const LC = window.LightweightCharts;
    const chart = baseChart(el, colors);
    const returns = data.kind === "returns";
    const priceFormat = {
      type: "custom", minMove: 0.01,
      formatter: returns ? pct : (v) => nf0.format(v),
    };
    const items = [];
    data.series.forEach((s, i) => {
      const color = colors.series[i % colors.series.length];
      const line = chart.addSeries(LC.LineSeries, {
        color, lineWidth: 2, priceFormat, priceLineVisible: false, title: s.name,
      });
      line.setData(s.points);
      items.push([s.name, color]);
    });
    // Kıyaslamalar (piyasa başına bir endeks): ilki kendi renginde, sonrakiler noktalı
    (data.benchmarks || []).forEach((b, i) => {
      if (!b.points.length) return;
      const color = i === 0 ? colors.bench : colors.text;
      const bench = chart.addSeries(LC.LineSeries, {
        color, lineWidth: 2, lineStyle: i === 0 ? LC.LineStyle.Dashed : LC.LineStyle.Dotted,
        priceFormat, priceLineVisible: false, title: b.name,
      });
      bench.setData(b.points);
      items.push([b.name, color]);
    });
    legend(id, items);
    chart.timeScale().fitContent();
  }

  // Hisse: mumlar, SMA50/200, hacim bölmesi ve portföy işlemleri
  function stockChart(el, id, data, colors) {
    const LC = window.LightweightCharts;
    const chart = baseChart(el, colors);
    const priceFormat = { type: "custom", minMove: 0.01, formatter: (v) => nf2.format(v) };
    const candles = chart.addSeries(LC.CandlestickSeries, {
      upColor: colors.good, downColor: colors.bad, borderVisible: false,
      wickUpColor: colors.good, wickDownColor: colors.bad, priceFormat,
    });
    candles.setData(data.candles);
    const sma50 = chart.addSeries(LC.LineSeries, {
      color: colors.series[0], lineWidth: 1, priceFormat, priceLineVisible: false,
      lastValueVisible: false, crosshairMarkerVisible: false,
    });
    sma50.setData(data.sma50);
    const sma200 = chart.addSeries(LC.LineSeries, {
      color: colors.bench, lineWidth: 1, priceFormat, priceLineVisible: false,
      lastValueVisible: false, crosshairMarkerVisible: false,
    });
    sma200.setData(data.sma200);

    const volume = chart.addSeries(LC.HistogramSeries, {
      priceFormat: { type: "custom", minMove: 1, formatter: (v) => nfc.format(v) },
      priceLineVisible: false, lastValueVisible: false,
    }, 1);
    volume.setData(data.volume.map((v) => ({
      time: v.time, value: v.value, color: (v.up ? colors.good : colors.bad) + "80",
    })));
    const panes = chart.panes();
    if (panes.length > 1) panes[1].setHeight(110);

    // Yazılar sık işlemde üst üste biniyor; ayrıntı sayfadaki "Gerçekleşen emirler" tablosunda
    if (data.markers.length) {
      LC.createSeriesMarkers(candles, data.markers.map((m) => ({
        time: m.time, position: m.position, shape: m.shape,
        color: m.side === "buy" ? colors.good : colors.bad,
      })));
    }
    legend(id, [["SMA50", colors.series[0]], ["SMA200", colors.bench], ["Hacim", colors.text]]);
    const n = data.candles.length;
    chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, n - 260), to: n + 3 });
  }

  function drawCharts() {
    const nodes = document.querySelectorAll("[data-chart]");
    if (!nodes.length) return;
    if (!window.LightweightCharts) {
      nodes.forEach((el) => { el.textContent = "Grafik kitaplığı yüklenemedi (internet bağlantısı?)."; });
      return;
    }
    const colors = palette();
    nodes.forEach((el) => {
      const id = el.dataset.chart;
      const source = document.getElementById(id);
      if (!source) return;
      const data = JSON.parse(source.textContent);
      if (data.kind === "stock") stockChart(el, id, data, colors);
      else lineChart(el, id, data, colors);
    });
  }

  // Arama kutusu: data-filter="tablo-id" olan girdiye yazılanı içeren satırlar kalır
  function setupFilters() {
    document.querySelectorAll("input[data-filter]").forEach((input) => {
      const table = document.getElementById(input.dataset.filter);
      if (!table) return;
      input.addEventListener("input", () => {
        const query = input.value.trim().toLocaleUpperCase("tr");
        table.querySelectorAll("tbody tr").forEach((row) => {
          row.hidden = query !== "" && !row.textContent.toLocaleUpperCase("tr").includes(query);
        });
      });
    });
  }

  // Başlığa tıklayınca sırala; sayısal hücreler data-value ya da metinden okunur
  function cellValue(cell) {
    if (cell.dataset.value !== undefined) {
      return cell.dataset.value === "" ? -Infinity : Number(cell.dataset.value);
    }
    if (cell.classList.contains("num")) {
      const n = Number(cell.textContent.replace(/[^\d,-]/g, "").replace(",", "."));
      return Number.isNaN(n) ? -Infinity : n;
    }
    return cell.textContent.trim();
  }

  function setupSorting() {
    document.querySelectorAll("table.sortable").forEach((table) => {
      const headers = [...table.querySelectorAll("thead th")];
      headers.forEach((th, index) => {
        th.addEventListener("click", () => {
          const ascending = th.getAttribute("aria-sort") !== "ascending";
          headers.forEach((h) => h.removeAttribute("aria-sort"));
          th.setAttribute("aria-sort", ascending ? "ascending" : "descending");
          const body = table.tBodies[0];
          const rows = [...body.rows];
          rows.sort((a, b) => {
            const x = cellValue(a.cells[index]);
            const y = cellValue(b.cells[index]);
            const order = typeof x === "number" && typeof y === "number"
              ? x - y : String(x).localeCompare(String(y), "tr");
            return ascending ? order : -order;
          });
          body.append(...rows);
        });
      });
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    drawCharts();
    setupFilters();
    setupSorting();
  });
})();
