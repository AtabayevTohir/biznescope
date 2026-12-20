/* Dashboard motion: numbers count up, sparklines draw, all once on load. Skipped when the user asks for less motion. */
(function () {
  const calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const thin = "\u202f";
  function group(n) { return Math.round(n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, thin); }
  function compact(n) {  // same output as the server's |compact filter
    const a = Math.abs(n);
    let s;
    if (a >= 1e9) s = (n / 1e9).toFixed(2) + " mlrd";
    else if (a >= 1e6) s = (n / 1e6).toFixed(1) + " mln";
    else if (a >= 1e4) s = (n / 1e3).toFixed(0) + " ming";
    else return group(n);
    return s.replace(".", ",");
  }
  const fmt = { compact, int: group };

  // Count-up
  document.querySelectorAll("[data-count]").forEach((el) => {
    const target = parseFloat(el.dataset.count);
    const f = fmt[el.dataset.fmt] || group;
    if (calm || !isFinite(target) || target === 0) return;
    const t0 = performance.now(), dur = 900;
    const ease = (t) => 1 - Math.pow(1 - t, 3);
    (function tick(now) {
      const t = Math.min(1, (now - t0) / dur);
      el.textContent = f(target * ease(t));
      if (t < 1) requestAnimationFrame(tick);
    })(t0);
  });

  // Sparklines
  const NS = "http://www.w3.org/2000/svg";
  document.querySelectorAll("svg.spark[data-spark]").forEach((svg) => {
    let pts;
    try { pts = JSON.parse(svg.dataset.spark); } catch (e) { return; }
    if (!pts || pts.length < 2) { svg.remove(); return; }
    const W = 120, H = 32, pad = 3;
    const min = Math.min(...pts), max = Math.max(...pts), span = (max - min) || 1;
    const xy = pts.map((v, i) => [i / (pts.length - 1) * W, H - pad - (v - min) / span * (H - pad * 2)]);
    // smooth curve through the points
    let d = "M" + xy[0][0].toFixed(1) + " " + xy[0][1].toFixed(1);
    for (let i = 1; i < xy.length; i++) {
      const [x0, y0] = xy[i - 1], [x1, y1] = xy[i], cx = (x0 + x1) / 2;
      d += ` C${cx.toFixed(1)} ${y0.toFixed(1)} ${cx.toFixed(1)} ${y1.toFixed(1)} ${x1.toFixed(1)} ${y1.toFixed(1)}`;
    }
    const area = document.createElementNS(NS, "path");
    area.setAttribute("d", d + ` L${W} ${H} L0 ${H} Z`);
    area.setAttribute("class", "sp-area");
    const line = document.createElementNS(NS, "path");
    line.setAttribute("d", d);
    line.setAttribute("class", "sp-line");
    svg.append(area, line);
    if (!calm) {
      const len = line.getTotalLength();
      line.style.strokeDasharray = len;
      line.style.strokeDashoffset = len;
      line.getBoundingClientRect();
      line.style.transition = "stroke-dashoffset 1s cubic-bezier(0.22, 1, 0.36, 1) 200ms";
      line.style.strokeDashoffset = 0;
    }
  });
})();
