/* Click a KPI card: it grows into a sheet with a full chart for the selected period. No page reload.
   Data comes from #kpi-data, which the period switch swaps in, so the sheet always matches the period. */
(function () {
  const modal = document.getElementById("kpi-modal");
  if (!modal) return;
  const sheet = modal.querySelector(".kpi-sheet");
  const MONTHS = ["yan", "fev", "mar", "apr", "may", "iyun", "iyul", "avg", "sen", "okt", "noy", "dek"];
  const mono = '"Geist Mono", ui-monospace, Menlo, monospace';
  let chart = null, lastCard = null;

  const fmtDate = (iso) => { const d = new Date(iso + "T00:00:00"); return d.getDate() + "-" + MONTHS[d.getMonth()]; };
  const compact = (n) => {
    const a = Math.abs(n);
    if (a >= 1e9) return (n / 1e9).toFixed(2).replace(".", ",") + " mlrd";
    if (a >= 1e6) return (n / 1e6).toFixed(1).replace(".", ",") + " mln";
    if (a >= 1e3) return Math.round(n / 1e3) + " ming";
    return Math.round(n).toString();
  };
  const money = (n) => Math.round(n).toLocaleString("ru-RU").replace(/[\s,]/g, " ");
  const stat = (label, value, tone) => '<div class="kpi-stat"><span>' + label + '</span><b class="' + (tone || "") + '">' + value + "</b></div>";

  function data() {
    const el = document.getElementById("kpi-data");
    try { return JSON.parse(el.textContent); } catch (e) { return null; }
  }

  function summary(labels, vals) {
    let sum = 0, max = -Infinity, min = Infinity, iMax = 0, iMin = 0;
    // The last bucket is today or this week, still filling up: count it in totals, not as the low point
    vals.forEach((v, i) => { sum += v; if (v > max) { max = v; iMax = i; } if ((i < vals.length - 1 || vals.length < 2) && v < min) { min = v; iMin = i; } });
    return { sum, avg: vals.length ? sum / vals.length : 0, max, min, maxL: labels[iMax], minL: labels[iMin] };
  }

  function build(kind, D) {
    const s = D.s, unit = s.step === "day" ? "kunlik" : s.step === "week" ? "haftalik" : "oylik";
    const per = s.step === "day" ? "kuniga" : s.step === "week" ? "haftasiga" : "oyiga";
    let cfg, title, kicker, stats, note;
    const scales = {
      x: { grid: { display: false }, border: { display: false },
           ticks: { maxRotation: 0, autoSkip: true, maxTicksLimit: 8, callback: function (v) { return fmtDate(this.getLabelForValue(v)); } } },
      y: { beginAtZero: true, grid: { color: "rgba(23,23,23,0.06)" }, border: { display: false },
           ticks: { maxTicksLimit: 5, callback: (v) => compact(v) } },
    };
    const tooltip = { backgroundColor: "#171717", padding: 10, cornerRadius: 8, displayColors: false,
      titleFont: { family: mono, size: 11 }, bodyFont: { family: mono, size: 12 },
      callbacks: { title: (it) => it.length ? fmtDate(it[0].label) : "",
                   label: (c) => c.raw == null ? null : c.dataset.label + ": " + money(c.raw) + " so'm" } };

    if (kind === "revenue" || kind === "profit") {
      const vals = kind === "revenue" ? s.revenue : s.profit;
      const sm = summary(s.labels, vals);
      const color = kind === "revenue" ? "#14213d" : "#2f5fd0";
      title = kind === "revenue" ? "Tushum" : "Yalpi foyda";
      kicker = D.period + " · " + unit;
      stats = stat("Jami", compact(sm.sum) + " so'm") + stat("O'rtacha " + per, compact(sm.avg) + " so'm") +
              stat("Eng yaxshi", compact(sm.max) + " · " + fmtDate(sm.maxL), "pos") + stat("Eng past", compact(sm.min) + " · " + fmtDate(sm.minL), "neg");
      if (kind === "profit") stats = stat("Marja", String(D.margin).replace(".", ",") + "%") + stats;
      note = "Ustunlar — " + unit + " " + title.toLowerCase() + ", chiziq — o'rtacha. Ustun ustiga olib boring: aniq qiymat";
      const avgLine = vals.map(() => Math.round(sm.avg));
      cfg = { type: "bar", data: { labels: s.labels, datasets: [
          { type: "line", label: "O'rtacha", data: avgLine, borderColor: "#c88a12", borderDash: [6, 5], borderWidth: 1.5, pointRadius: 0, order: 0 },
          { label: title, data: vals, backgroundColor: vals.map((v) => v === sm.max ? "#157347" : color + "cc"), borderRadius: 4, maxBarThickness: 26, order: 1 } ] },
        options: { scales, plugins: { legend: { display: false }, tooltip } } };
    } else {
      const o0 = D.o, cut = Math.max(0, o0.split - 60);
      const o = { labels: o0.labels.slice(cut), history: o0.history.slice(cut), forecast: o0.forecast.slice(cut),
                  low: o0.low.slice(cut), high: o0.high.slice(cut), split: o0.split - cut };
      const fc = o.forecast.filter((v, i) => v != null && i >= o.split);
      const sm = summary(o.labels.slice(o.split), fc);
      title = "Keyingi 30 kun prognozi"; kicker = "Tushum · haqiqiy va prognoz";
      stats = stat("Kutilayotgan tushum", compact(sm.sum) + " so'm", "pos") + stat("Oraliq", compact(D.low) + " – " + compact(D.high)) +
              stat("O'rtacha kuniga", compact(sm.avg) + " so'm") + stat("Ishonch", D.conf + "%");
      note = "Oxirgi 60 kun va keyingi 30 kun. Qora — haqiqiy savdo, yashil uzuq chiziq — prognoz, och yashil — 80% ishonch oralig'i";
      cfg = { type: "line", data: { labels: o.labels, datasets: [
          { label: "Yuqori", data: o.high, borderWidth: 0, pointRadius: 0, fill: "+1", backgroundColor: "rgba(21,115,71,0.12)" },
          { label: "Past", data: o.low, borderWidth: 0, pointRadius: 0, fill: false },
          { label: "Haqiqiy", data: o.history, borderColor: "#14213d", borderWidth: 1.8, pointRadius: 0, tension: 0.35 },
          { label: "Prognoz", data: o.forecast, borderColor: "#157347", borderDash: [6, 5], borderWidth: 2, pointRadius: 0, tension: 0.35 } ] },
        options: { scales, plugins: { legend: { display: false }, tooltip: Object.assign({}, tooltip, { filter: (it) => it.dataset.label === "Haqiqiy" || it.dataset.label === "Prognoz" }) } } };
    }
    cfg.options.responsive = true; cfg.options.maintainAspectRatio = false;
    cfg.options.interaction = { mode: "index", intersect: false };
    cfg.options.animation = { duration: 700, easing: "easeOutCubic", delay: (c) => c.type === "data" ? c.dataIndex * 12 : 0 };
    return { cfg, title, kicker, stats, note };
  }

  function open(card) {
    const D = data(); if (!D || !window.Chart) return;
    const b = build(card.dataset.kpi, D);
    document.getElementById("kpi-title").textContent = b.title;
    document.getElementById("kpi-kicker").textContent = b.kicker;
    document.getElementById("kpi-stats").innerHTML = b.stats;
    document.getElementById("kpi-note").textContent = b.note;
    lastCard = card;
    modal.hidden = false;
    // Grow from the card: start at the card's box, animate to the sheet's own box
    const from = card.getBoundingClientRect(), to = sheet.getBoundingClientRect();
    const sx = from.width / to.width, sy = from.height / to.height;
    const dx = from.left - to.left, dy = from.top - to.top;
    sheet.animate([
      { transform: `translate(${dx}px, ${dy}px) scale(${sx}, ${sy})`, opacity: 0.4, borderRadius: "16px" },
      { transform: "none", opacity: 1 }],
      { duration: 420, easing: "cubic-bezier(.2,.8,.2,1)" });
    modal.classList.add("on");
    if (chart) chart.destroy();
    Chart.defaults.font.family = mono; Chart.defaults.font.size = 11; Chart.defaults.color = "#8a8a8a";
    setTimeout(() => { chart = new Chart(document.getElementById("kpi-canvas"), b.cfg); }, 180);
    if (window.lucide) lucide.createIcons();
    modal.querySelector(".kpi-x").focus({ preventScroll: true });
  }

  function close() {
    if (modal.hidden) return;
    const card = lastCard;
    modal.classList.remove("on");
    let anim = null;
    if (card) {
      const from = card.getBoundingClientRect(), to = sheet.getBoundingClientRect();
      anim = sheet.animate([{ transform: "none", opacity: 1 },
        { transform: `translate(${from.left - to.left}px, ${from.top - to.top}px) scale(${from.width / to.width}, ${from.height / to.height})`, opacity: 0 }],
        { duration: 280, easing: "cubic-bezier(.4,0,.6,1)" });
    }
    const done = () => { modal.hidden = true; if (chart) { chart.destroy(); chart = null; } if (card) card.focus({ preventScroll: true }); };
    anim ? (anim.onfinish = done) : done();
  }

  document.addEventListener("click", (e) => {
    const card = e.target.closest("[data-kpi]");
    if (card && !e.target.closest("a")) { open(card); return; }
    if (e.target.closest("#kpi-modal [data-close]")) close();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") close();
    const card = e.target.closest && e.target.closest("[data-kpi]");
    if (card && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); open(card); }
  });
})();
