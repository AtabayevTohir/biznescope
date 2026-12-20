/* Shared Chart.js styling: muted grid, mono labels, one accent per chart. */
(function () {
  const MONTHS = ["yan", "fev", "mar", "apr", "may", "iyun", "iyul", "avg", "sen", "okt", "noy", "dek"];
  const C = {
    accent: "#157347", accentSoft: "rgba(21,115,71,0.10)", ink: "#14213d", neutral: "#a3a3a3",
    neutralLight: "#d4d4d4", grid: "rgba(23,23,23,0.06)", label: "#8a8a8a",
  };
  const mono = '"Geist Mono", ui-monospace, Menlo, monospace';

  function fmtDate(iso) {
    const d = new Date(iso + "T00:00:00");
    return d.getDate() + "-" + MONTHS[d.getMonth()];
  }
  function compact(n) {
    const a = Math.abs(n);
    if (a >= 1e9) return (n / 1e9).toFixed(1).replace(".", ",") + " mlrd";
    if (a >= 1e6) return (n / 1e6).toFixed(1).replace(".", ",") + " mln";
    if (a >= 1e3) return Math.round(n / 1e3) + " ming";
    return Math.round(n).toString();
  }
  function money(n) {
    return Math.round(n).toLocaleString("ru-RU").replace(/,/g, " ");
  }

  function base(opts) {
    if (!window.Chart) return null;
    Chart.defaults.font.family = mono;
    Chart.defaults.font.size = 11;
    Chart.defaults.color = C.label;
    return {
      responsive: true, maintainAspectRatio: false, animation: { duration: 400 },
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          backgroundColor: "#171717", titleFont: { family: mono, size: 11 }, bodyFont: { family: mono, size: 12 },
          padding: 10, cornerRadius: 8, displayColors: false,
          callbacks: {
            title: (items) => items.length ? fmtDate(items[0].label) : "",
            label: (ctx) => ctx.raw == null ? null : (ctx.dataset.label + ": " + (opts.unit === "qty" ? ctx.raw.toFixed(1) : money(ctx.raw) + " so'm")),
          },
        },
      },
      scales: {
        x: {
          grid: { display: false }, border: { display: false },
          ticks: { maxRotation: 0, autoSkip: true, maxTicksLimit: 8, callback: function (v) { return fmtDate(this.getLabelForValue(v)); } },
        },
        y: {
          beginAtZero: true, grid: { color: C.grid }, border: { display: false },
          ticks: { maxTicksLimit: 5, callback: (v) => opts.unit === "qty" ? v : compact(v) },
        },
      },
    };
  }

  // Trailing moving average for display: daily retail sales are spiky, a 7-day line shows the shape.
  function smooth(data, w) {
    const ma = (arr) => arr.map((v, i) => {
      if (v == null) return null;
      const win = arr.slice(Math.max(0, i - w + 1), i + 1).filter((x) => x != null);
      return win.reduce((a, b) => a + b, 0) / win.length;
    });
    // history and forecast are smoothed as one series so the join stays continuous
    const joined = data.history.map((v, i) => (v != null ? v : data.forecast[i]));
    const sm = ma(joined);
    const out = Object.assign({}, data);
    out.history = data.history.map((v, i) => (v == null ? null : sm[i]));
    out.forecast = data.forecast.map((v, i) => (v == null ? null : sm[i]));
    // a 7-day average is steadier than a single day: the range narrows by about sqrt(7)
    const k = 1 / Math.sqrt(w);
    out.low = data.low.map((v, i) => (v == null || out.forecast[i] == null ? null
      : Math.max(0, out.forecast[i] - (data.forecast[i] - v) * k)));
    out.high = data.high.map((v, i) => (v == null || out.forecast[i] == null ? null
      : out.forecast[i] + (v - data.forecast[i]) * k));
    return out;
  }

  window.BizCharts = {
    C, fmtDate, compact, money, smooth,
    revenue(el, data) {
      const o = base({});
      return new Chart(el, {
        type: "line",
        data: {
          labels: data.labels,
          datasets: [
            { label: "Tushum", data: data.revenue, borderColor: C.accent, backgroundColor: C.accentSoft, fill: true,
              borderWidth: 2, tension: 0.35, pointRadius: 0, pointHoverRadius: 4 },
            { label: "Yalpi foyda", data: data.profit, borderColor: C.neutral, borderWidth: 1.5, borderDash: [4, 4],
              tension: 0.35, pointRadius: 0, pointHoverRadius: 3, fill: false },
          ],
        },
        options: o,
      });
    },
    forecast(el, data, unit, opts) {
      const o = base({ unit });
      const split = data.split;
      const calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      if (opts && opts.draw && !calm) {
        // Lines draw left to right, point by point (about one second in total).
        const step = 1100 / Math.max(1, data.labels.length);
        const prevY = (ctx) => ctx.index === 0
          ? ctx.chart.scales.y.getPixelForValue(0)
          : ctx.chart.getDatasetMeta(ctx.datasetIndex).data[ctx.index - 1].getProps(["y"], true).y;
        o.animation = {
          x: { type: "number", easing: "linear", duration: step, from: NaN,
               delay(ctx) { if (ctx.type !== "data" || ctx.xStarted) return 0; ctx.xStarted = true; return ctx.index * step; } },
          y: { type: "number", easing: "linear", duration: step, from: prevY,
               delay(ctx) { if (ctx.type !== "data" || ctx.yStarted) return 0; ctx.yStarted = true; return ctx.index * step; } },
        };
      }
      return new Chart(el, {
        type: "line",
        data: {
          labels: data.labels,
          datasets: [
            { label: "Yuqori chegara", data: data.high, borderWidth: 0, pointRadius: 0, fill: "+1",
              backgroundColor: "rgba(21,115,71,0.12)", tension: 0.35 },
            { label: "Quyi chegara", data: data.low, borderWidth: 0, pointRadius: 0, fill: false, tension: 0.35 },
            { label: "Haqiqiy", data: data.history, borderColor: C.ink, borderWidth: 1.5, tension: 0.3,
              pointRadius: 0, pointHoverRadius: 3, spanGaps: false },
            { label: "Prognoz", data: data.forecast, borderColor: C.accent, borderWidth: 2, borderDash: [5, 4],
              tension: 0.35, pointRadius: 0, pointHoverRadius: 4 },
          ],
        },
        options: Object.assign(o, {
          plugins: Object.assign(o.plugins, {
            tooltip: Object.assign(o.plugins.tooltip, {
              filter: (item) => item.datasetIndex >= 2 && item.raw != null,
            }),
          }),
        }),
        plugins: [{
          id: "todayLine",
          afterDatasetsDraw(chart) {
            const x = chart.scales.x.getPixelForValue(split);
            const { top, bottom } = chart.chartArea;
            const ctx = chart.ctx;
            ctx.save();
            ctx.strokeStyle = "rgba(23,23,23,0.18)";
            ctx.setLineDash([2, 3]);
            ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, bottom); ctx.stroke();
            ctx.setLineDash([]);
            ctx.fillStyle = "#737373";
            ctx.font = "11px " + mono;
            ctx.fillText("bugun", x + 6, top + 10);
            ctx.restore();
          },
        }],
      });
    },
  };
})();
