/* Liquid-glass segmented control.
   A glass pill sits under the active option. Click an option and the pill glides there; or grab the pill
   (mouse or finger) and drag it freely — it follows your finger, stretches a little, and snaps to the nearest
   option when you let go. Arrow keys move it too.
   The control fires a "seg:change" event with {href, el}. If the page handles it (event.preventDefault()),
   nothing reloads; otherwise the link opens normally after the pill has moved. */
(function () {
  const calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function setup(seg) {
    const items = Array.from(seg.querySelectorAll("a"));
    if (!items.length) return;
    const pill = document.createElement("span");
    pill.className = "seg-glass";
    pill.setAttribute("aria-hidden", "true");
    seg.prepend(pill);
    seg.classList.add("glass");

    let current = items.find((a) => a.classList.contains("on")) || items[0];
    const box = (a) => ({ x: a.offsetLeft, w: a.offsetWidth });
    function place(x, w, instant) {
      if (instant) pill.classList.add("no-anim");
      pill.style.setProperty("--x", x + "px");
      pill.style.setProperty("--w", w + "px");
      if (instant) { pill.getBoundingClientRect(); pill.classList.remove("no-anim"); }
    }
    function mark(a) {
      items.forEach((i) => {
        const on = i === a;
        i.classList.toggle("on", on);
        i.setAttribute("aria-selected", on ? "true" : "false");
        i.tabIndex = on ? 0 : -1;
      });
    }
    function select(a, fromDrag) {
      const b = box(a);
      place(b.x, b.w);
      mark(a);
      if (a === current && !fromDrag) return;
      if (a === current) return;
      current = a;
      const ev = new CustomEvent("seg:change", { cancelable: true, detail: { href: a.href, el: a } });
      const handled = !seg.dispatchEvent(ev);
      if (!handled) setTimeout(() => { location.href = a.href; }, calm ? 0 : 260);
    }
    mark(current);
    const b0 = box(current);
    place(b0.x, b0.w, true);
    window.addEventListener("resize", () => { const b = box(current); place(b.x, b.w, true); });
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { const b = box(current); place(b.x, b.w, true); });

    // Click
    let suppressClick = false;
    items.forEach((a) => a.addEventListener("click", (e) => {
      e.preventDefault();
      if (suppressClick) { suppressClick = false; return; }
      select(a);
    }));

    // Keyboard
    seg.addEventListener("keydown", (e) => {
      const i = items.indexOf(document.activeElement);
      if (i < 0) return;
      let n = null;
      if (e.key === "ArrowRight") n = items[Math.min(items.length - 1, i + 1)];
      if (e.key === "ArrowLeft") n = items[Math.max(0, i - 1)];
      if (e.key === "Home") n = items[0];
      if (e.key === "End") n = items[items.length - 1];
      if (n) { e.preventDefault(); n.focus(); select(n); }
    });

    // Drag: grab anywhere on the control, the pill follows the pointer
    let drag = null;
    seg.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      const r = seg.getBoundingClientRect();
      const b = box(current);
      drag = { id: e.pointerId, startX: e.clientX, left: r.left, pillX: b.x, moved: false, grabbed: e.clientX - r.left >= b.x && e.clientX - r.left <= b.x + b.w };
    });
    seg.addEventListener("pointermove", (e) => {
      if (!drag || e.pointerId !== drag.id) return;
      const dx = e.clientX - drag.startX;
      if (!drag.moved && Math.abs(dx) < 4) return;
      if (!drag.moved) {
        drag.moved = true;
        seg.setPointerCapture(e.pointerId);
        pill.classList.add("dragging");
      }
      // From the pill: move it by the drag distance. From elsewhere: centre it under the finger.
      const nearest = nearestTo(e.clientX - drag.left);
      const w = box(nearest).w;
      const min = items[0].offsetLeft, max = items[items.length - 1].offsetLeft + items[items.length - 1].offsetWidth - w;
      let x = drag.grabbed ? drag.pillX + dx : e.clientX - drag.left - w / 2;
      x = Math.max(min - 6, Math.min(max + 6, x));  // a little give past the ends
      place(x, w);
      items.forEach((i) => i.classList.toggle("near", i === nearest));
    });
    function end(e) {
      if (!drag || e.pointerId !== drag.id) return;
      const moved = drag.moved;
      if (moved) {
        pill.classList.remove("dragging");
        items.forEach((i) => i.classList.remove("near"));
        suppressClick = true;
        setTimeout(() => { suppressClick = false; }, 0);
        select(nearestTo(e.clientX - drag.left), true);
      }
      drag = null;
    }
    seg.addEventListener("pointerup", end);
    seg.addEventListener("pointercancel", (e) => { if (drag) { pill.classList.remove("dragging"); const b = box(current); place(b.x, b.w); drag = null; } });

    function nearestTo(localX) {
      let best = items[0], bestD = Infinity;
      items.forEach((a) => {
        const c = a.offsetLeft + a.offsetWidth / 2, d = Math.abs(c - localX);
        if (d < bestD) { bestD = d; best = a; }
      });
      return best;
    }
  }

  document.querySelectorAll(".seg[data-glass]").forEach(setup);
})();
