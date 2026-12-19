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

  window.BizCharts = {
    C, fmtDate, compact, money,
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
    forecast(el, data, unit) {
      const o = base({ unit });
      const split = data.split;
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
