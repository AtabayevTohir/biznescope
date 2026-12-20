"""Tools the shop assistant can call. Every tool is scoped to one business and built on the same engines
as the dashboard, so the assistant can only state numbers the app itself computed.

Each tool returns (data_for_model, card_for_ui_or_None). Only draft_purchase_order writes anything, and it
writes a DRAFT that the owner must approve in the UI.
"""
import difflib
from datetime import timedelta

from django.db.models import Sum
from django.urls import reverse

from core.models import Forecast, Product, Recommendation
from core.services import analytics, benchmark, forecasting, purchasing
from core.services.analytics import today

PERIOD_ENUM = ["today", "7d", "30d", "6m", "all"]


def r0(x):
    return int(round(float(x or 0)))


def find_product(business, query):
    """Best fuzzy match on name/SKU/barcode within this business."""
    q = (query or "").strip().lower()
    if not q:
        return None
    prods = list(business.products.filter(is_active=True))
    for p in prods:
        if q in (p.sku.lower(), p.barcode):
            return p
    contains = [p for p in prods if q in p.name.lower()]
    if contains:
        return sorted(contains, key=lambda p: len(p.name))[0]
    names = {p.name.lower(): p for p in prods}
    best = difflib.get_close_matches(q, list(names), n=1, cutoff=0.45)
    if best:
        return names[best[0]]
    # word overlap fallback ("xudi" -> "Erkaklar xudisi")
    for p in prods:
        if any(w and w[:4] in p.name.lower() for w in q.split() if len(w) >= 4):
            return p
    return None


# ------------------------------------------------------------------ tool implementations

def get_overview(business, period="30d"):
    period = period if period in PERIOD_ENUM else "30d"
    d = analytics.dashboard(business, period)
    data = {"period": d["period_label"], "from": str(d["start"]), "to": str(d["end"]),
            "revenue_som": r0(d["revenue"]), "gross_profit_som": r0(d["gross_profit"]),
            "gross_margin_pct": round(d["gross_margin"], 1), "orders": d["orders"],
            "avg_order_value_som": r0(d["aov"]), "units_sold": d["units"],
            "revenue_change_vs_previous_pct": None if d["growth"] is None else round(d["growth"], 1),
            "net_profit_som": None if d["net_profit"] is None else r0(d["net_profit"]),
            "best_product": d["best"]["product__name"] if d["best"] else None}
    items = [{"label": "Tushum", "value": data["revenue_som"], "fmt": "som",
              "change": data["revenue_change_vs_previous_pct"]},
             {"label": "Yalpi foyda", "value": data["gross_profit_som"], "fmt": "som",
              "sub": f"marja {data['gross_margin_pct']}%"},
             {"label": "Buyurtmalar", "value": data["orders"], "fmt": "int",
              "sub": f"o'rtacha chek {data['avg_order_value_som']:,} so'm".replace(",", " ")}]
    if data["net_profit_som"] is not None:
        items.append({"label": "Sof foyda", "value": data["net_profit_som"], "fmt": "som"})
    return data, {"type": "stats", "title": f"Ko'rsatkichlar · {d['period_label']}", "items": items,
                  "source": f"{d['start']} – {d['end']} savdolari", "link": reverse("dashboard") + f"?period={period}"}


def top_products(business, period="30d", metric="revenue", order="top", limit=5):
    period = period if period in PERIOD_ENUM else "30d"
    metric = metric if metric in ("revenue", "profit", "units") else "revenue"
    limit = max(1, min(int(limit or 5), 10))
    start, end, *_ = analytics.period_range(business, period)
    rows = list(business.sales.filter(date__range=(start, end)).values("product__name")
                .annotate(units=Sum("quantity"), revenue=Sum("total_revenue"), cost=Sum("total_cost")))
    for r in rows:
        r["profit"] = r["revenue"] - r["cost"]
    rows.sort(key=lambda r: r[metric], reverse=(order != "bottom"))
    rows = rows[:limit]
    data = [{"product": r["product__name"], "units": r["units"], "revenue_som": r0(r["revenue"]),
             "profit_som": r0(r["profit"])} for r in rows]
    label = {"revenue": "tushum", "profit": "yalpi foyda", "units": "sotilgan miqdor"}[metric]
    top = max((abs(float(r[metric])) for r in rows), default=1) or 1
    card = {"type": "ranked", "title": f"{'Eng kam' if order == 'bottom' else 'Eng ko`p'} {label} · {start} – {end}".replace("`", "'"),
            "rows": [{"name": r["product__name"], "value": r0(r[metric]), "fmt": "int" if metric == "units" else "som",
                      "pct": abs(float(r[metric])) / top * 100} for r in rows],
            "source": "savdolar jadvali", "link": reverse("products")}
    return {"period": f"{start}..{end}", "metric": metric, "order": order, "rows": data}, card


def product_details(business, query):
    p = find_product(business, query)
    if not p:
        names = list(business.products.filter(is_active=True).values_list("name", flat=True)[:40])
        return {"found": False, "query": query, "available_products": names}, None
    m = analytics.product_metrics(business).get(p.id, {})
    f = Forecast.objects.filter(product=p).first() or None
    if f is None:
        forecasting.run_forecasts(business)
        f = Forecast.objects.filter(product=p).first()
    data = {"found": True, "name": p.name, "sku": p.sku, "category": p.category, "unit": p.unit,
            "price_som": r0(p.selling_price), "cost_som": r0(p.purchase_cost), "margin_pct": round(p.margin_pct, 1),
            "stock": p.stock_quantity, "min_stock": p.min_stock, "sold_last_30d": m.get("qty_30", 0),
            "sold_previous_30d": m.get("qty_prev_30", 0),
            "days_of_stock_left": None if m.get("days_left") is None else round(m["days_left"], 1),
            "last_sale": str(m.get("last_sale")) if m.get("last_sale") else None}
    if f:
        data.update({"forecast_next_30d": round(f.qty, 1), "forecast_range": [round(f.qty_low), round(f.qty_high)],
                     "forecast_method": forecasting.METHOD_LABELS.get(f.method), "forecast_confidence": f.confidence,
                     "forecast_error_wmape_pct": None if f.wmape is None else round(f.wmape * 100)})
    items = [{"label": "Qoldiq", "value": p.stock_quantity, "fmt": "int", "sub": p.unit},
             {"label": "30 kunda sotildi", "value": data["sold_last_30d"], "fmt": "int",
              "sub": f"oldin {data['sold_previous_30d']}"},
             {"label": "Marja", "value": data["margin_pct"], "fmt": "pct"}]
    if f:
        items.append({"label": "Prognoz, 30 kun", "value": round(f.qty), "fmt": "int",
                      "sub": f"{round(f.qty_low)}–{round(f.qty_high)}"})
    return data, {"type": "stats", "title": p.name, "items": items, "runway": data["days_of_stock_left"],
                  "source": f"SKU {p.sku}", "link": reverse("product_edit", args=[p.pk])}


def forecast_summary(business, limit=8):
    o = forecasting.business_outlook(business)
    rows = o["rows"][: max(1, min(int(limit or 8), 15))]
    data = {"expected_revenue_next_30d_som": r0(o["revenue"]),
            "revenue_range_80pct": [r0(o["revenue_low"]), r0(o["revenue_high"])],
            "expected_gross_profit_som": r0(o["profit"]),
            "weighted_error_wmape_pct": None if o["wmape"] is None else round(o["wmape"] * 100),
            "products": [{"product": r["f"].product.name, "units": round(r["f"].qty), "range": [round(r["f"].qty_low), round(r["f"].qty_high)],
                          "stock": r["f"].product.stock_quantity, "confidence": r["f"].confidence,
                          "trend_pct": round(r["f"].trend_pct)} for r in rows]}
    top = max((r["revenue"] for r in rows), default=1) or 1
    return data, {"type": "ranked", "title": "Keyingi 30 kun · kutilayotgan tushum",
                  "headline": {"value": data["expected_revenue_next_30d_som"], "fmt": "som",
                               "sub": f"80% oraliq {data['revenue_range_80pct'][0]:,} – {data['revenue_range_80pct'][1]:,} so'm".replace(",", " ")},
                  "rows": [{"name": r["f"].product.name, "value": r0(r["revenue"]), "fmt": "som",
                            "pct": r["revenue"] / top * 100} for r in rows],
                  "source": "prognoz dvigateli, 28 kunlik tekshiruv", "link": reverse("forecast")}


def list_recommendations(business, kind=""):
    qs = Recommendation.objects.filter(business=business, is_done=False).select_related("product")
    if not qs.exists():
        from core.services import recommendations
        recommendations.generate(business)
        qs = Recommendation.objects.filter(business=business, is_done=False).select_related("product")
    if kind:
        qs = qs.filter(kind=kind)
    rows = list(qs[:8])
    data = [{"kind": r.kind, "priority": r.priority, "title": r.title, "detail": r.detail, "action": r.action,
             "impact_som": int(r.impact), "metrics": r.metrics} for r in rows]
    card = {"type": "recs", "title": "Tavsiyalar", "rows": [{"title": r.title, "action": r.action, "priority": r.priority}
                                                            for r in rows[:5]],
            "source": "tavsiyalar dvigateli", "link": reverse("recommendations")}
    return {"recommendations": data}, card


def explain_sales_change(business, period="30d"):
    period = period if period in ("7d", "30d", "6m") else "30d"
    start, end, pstart, pend, label = analytics.period_range(business, period)
    cur = dict(business.sales.filter(date__range=(start, end)).values_list("product__name").annotate(r=Sum("total_revenue")))
    prev = dict(business.sales.filter(date__range=(pstart, pend)).values_list("product__name").annotate(r=Sum("total_revenue")))
    names = set(cur) | set(prev)
    deltas = sorted(((n, float(cur.get(n, 0)) - float(prev.get(n, 0))) for n in names), key=lambda x: x[1])
    total_cur, total_prev = float(sum(cur.values()) or 0), float(sum(prev.values()) or 0)
    data = {"period": f"{start}..{end}", "previous_period": f"{pstart}..{pend}",
            "revenue_som": r0(total_cur), "previous_revenue_som": r0(total_prev),
            "change_som": r0(total_cur - total_prev),
            "change_pct": round((total_cur - total_prev) / total_prev * 100, 1) if total_prev else None,
            "biggest_drops": [{"product": n, "change_som": r0(d)} for n, d in deltas[:3] if d < 0],
            "biggest_gains": [{"product": n, "change_som": r0(d)} for n, d in reversed(deltas[-3:]) if d > 0]}
    rows = [{"name": x["product"], "value": x["change_som"], "fmt": "delta"} for x in data["biggest_gains"] + data["biggest_drops"]]
    top = max((abs(r["value"]) for r in rows), default=1) or 1
    for r in rows:
        r["pct"] = abs(r["value"]) / top * 100
    return data, {"type": "ranked", "title": f"O'zgarish sabablari · {label}, oldingi davrga nisbatan",
                  "headline": {"value": data["change_som"], "fmt": "delta",
                               "sub": "" if data["change_pct"] is None else f"{data['change_pct']:+.1f}%"},
                  "rows": rows, "source": "mahsulotlar kesimida tushum farqi", "link": reverse("dashboard")}


def compare_to_peers(business):
    r = benchmark.ranking(business)
    if not r["enough"]:
        return {"enough_peers": False, "peers": r["peers"]}, None
    data = {"rank": r["rank"], "out_of": r["total"], "composite_percentile": round(r["score"]),
            "peer_data_is_synthetic_demo": r["synthetic"],
            "metrics": [{"metric": m["label"], "yours": round(m["own"], 1), "peer_median": round(m["median"], 1),
                         "percentile": round(m["pct"]), "unit": m["unit"]} for m in r["rows"]]}
    return data, {"type": "benchmark", "title": f"{r['total']} ta o'xshash do'kon orasida {r['rank']}-o'rin",
                  "synthetic": r["synthetic"],
                  "rows": [{"name": m["label"], "pct": m["pct"]} for m in r["rows"]],
                  "source": "anonim taqqoslash" + (" (sintetik demo)" if r["synthetic"] else ""), "link": reverse("ranking")}


def find_suppliers(business, product_query=""):
    me, items = benchmark.matches(business, limit=20)
    q = (product_query or "").lower()
    rows = []
    for m in items:
        p = m["profile"]
        offers = PartnerProfile_tags(p.offers)
        if q and not any(q[:4] in o for o in offers):
            continue
        if not offers:
            continue
        rows.append({"name": p.display_name, "role": p.get_role_display(), "offers": sorted(offers),
                     "match_pct": m["score"], "contact_shared": m["connected"]})
    rows = rows[:5]
    return {"suppliers": rows, "note": "Kontakt faqat ikki tomon roziligidan keyin ochiladi"}, {
        "type": "partners", "title": "Mos yetkazib beruvchilar",
        "rows": [{"name": r["name"], "sub": ", ".join(r["offers"][:4]), "pct": r["match_pct"], "connected": r["contact_shared"]}
                 for r in rows], "source": "hamkorlar tarmog'i", "link": reverse("matching")}


def PartnerProfile_tags(text):
    from core.models import PartnerProfile
    return PartnerProfile.tags(text)


def draft_purchase_order(business, items=None, note=""):
    lines = None
    missing = []
    if items:
        lines = []
        for it in items[:20]:
            p = find_product(business, it.get("product", ""))
            q = int(it.get("quantity") or 0)
            if p and q > 0:
                lines.append((p, q, "Yordamchi taklifi"))
            else:
                missing.append(it.get("product"))
    try:
        po = purchasing.draft(business, items=lines, by_agent=True, note=note or "")
    except purchasing.POError as e:
        return {"created": False, "error": str(e), "unmatched": missing}, None
    data = {"created": True, "status": "draft_needs_owner_approval", "number": po.number,
            "supplier": po.supplier.display_name if po.supplier else None,
            "lines": [{"product": l.product.name, "quantity": l.quantity, "unit_cost_som": r0(l.unit_cost)}
                      for l in po.lines.select_related("product")],
            "total_cost_som": r0(po.total_cost), "unmatched": missing}
    return data, {"type": "po", "number": po.number, "status": "Qoralama", "supplier": data["supplier"],
                  "lines": [{"name": l["product"], "qty": l["quantity"], "cost": l["unit_cost_som"] * l["quantity"]}
                            for l in data["lines"]],
                  "total": data["total_cost_som"], "link": reverse("po_detail", args=[po.pk])}


def inventory_summary(business):
    """Value of the goods on the shelf: at cost (money tied up) and at selling price (what it can bring in)."""
    products = list(business.products.filter(is_active=True))
    in_stock = [p for p in products if p.stock_quantity > 0]
    at_cost = sum(p.stock_quantity * p.purchase_cost for p in in_stock)
    at_price = sum(p.stock_quantity * p.selling_price for p in in_stock)
    out = [p.name for p in products if p.stock_quantity <= 0]
    low = [p.name for p in in_stock if p.stock_quantity <= p.min_stock]
    biggest = sorted(in_stock, key=lambda p: p.stock_quantity * p.purchase_cost, reverse=True)[:5]
    data = {"products_total": len(products), "products_in_stock": len(in_stock), "units_in_stock": sum(p.stock_quantity for p in in_stock),
            "stock_value_at_cost_som": r0(at_cost), "stock_value_at_selling_price_som": r0(at_price),
            "possible_gross_profit_som": r0(at_price - at_cost),
            "out_of_stock": out[:10], "out_of_stock_count": len(out), "low_stock": low[:10], "low_stock_count": len(low),
            "most_money_tied_up": [{"product": p.name, "units": p.stock_quantity, "value_at_cost_som": r0(p.stock_quantity * p.purchase_cost)}
                                   for p in biggest]}
    items = [{"label": "Sotish narxida", "value": data["stock_value_at_selling_price_som"], "fmt": "som",
              "sub": f"{data['units_in_stock']} dona, {len(in_stock)} mahsulot"},
             {"label": "Tannarxda", "value": data["stock_value_at_cost_som"], "fmt": "som", "sub": "omborga tikilgan pul"},
             {"label": "Tugagan", "value": len(out), "fmt": "int", "sub": f"kam qolgan: {len(low)}"}]
    return data, {"type": "stats", "title": "Ombordagi tovar", "items": items,
                  "source": "mahsulotlar qoldig'i", "link": reverse("products")}


def partner_moves(business, limit=5):
    """Slow stock a partner could take (sell or return) and low stock a partner could supply."""
    from core.services.partner_advice import Advisor
    adv = Advisor(business)
    pm = analytics.product_metrics(business)
    slow, low = [], []
    for p in business.products.filter(is_active=True, stock_quantity__gt=0):
        m = pm.get(p.id, {})
        dl = m.get("days_left")
        tied = float(p.stock_quantity * p.purchase_cost)
        if (dl is None or dl > 90) and tied >= 100_000:
            a = adv.for_slow(p)
            slow.append({"product": p.name, "days_of_stock": None if dl is None else round(dl), "money_tied_som": r0(tied),
                         "partner": a["partner"].display_name if a else None, "advice": a["text"] if a else "chegirma bilan soting"})
        elif dl is not None and dl < business.lead_time_days + 7:
            a = adv.for_low(p)
            low.append({"product": p.name, "days_left": round(dl, 1),
                        "partner": a["partner"].display_name if a else None, "advice": a["text"] if a else None})
    slow.sort(key=lambda x: -x["money_tied_som"])
    low.sort(key=lambda x: x["days_left"])
    data = {"slow_stock": slow[:limit], "running_low": low[:limit]}
    rows = [{"name": x["product"], "sub": x["advice"], "pct": None, "connected": False} for x in slow[:3] + low[:3]]
    return data, {"type": "partners", "title": "Hamkor bilan hal qilish", "rows": rows,
                  "source": "hamkorlar tarmog'i", "link": reverse("dashboard")}


def market_search(business, product="", side="sellers", quantity=None):
    """Ranked listings on the B2B market. side=sellers: who sells this (we buy). side=buyers: who wants it (we sell),
    with a suggested split of `quantity`. Only what other businesses published is used."""
    from core.services import market
    p = find_product(business, product) if product else None
    qty = int(quantity) if quantity else None
    if side == "buyers":
        rows, left = market.find_buyers(business, p, query=product, qty=qty)
    else:
        rows, left = market.find_sellers(business, p, query=product, need_qty=qty), None
    data = {"side": side, "product": p.name if p else product, "count": len(rows), "unallocated": left,
            "results": [{"business": r["name"], "title": r["listing"].title, "price_som": r0(r["listing"].price),
                         "unit": r["listing"].unit, "quantity": r["listing"].quantity,
                         "delivery_days": r["listing"].delivery_days, "completed_deals": r["completed"],
                         "match_score": r["score"], "why": r["reasons"],
                         **({"suggested_qty": r.get("suggested_qty")} if side == "buyers" else {})} for r in rows]}
    if side == "buyers":
        data["note"] = "Taqsimot faqat tavsiya: xaridor taklifni qabul qilmaguncha hech narsa sotilmagan"
    card_rows = [{"name": r["name"], "pct": r["score"],
                  "sub": f"{r0(r['listing'].price):,} so'm · {r['listing'].quantity} {r['listing'].unit}".replace(",", " ")
                         + (f" · taklif: {r['suggested_qty']} {r['listing'].unit}" if r.get("suggested_qty") else "")
                         + " · " + ", ".join(r["reasons"][:2]),
                  "connected": False} for r in rows[:5]]
    from urllib.parse import quote
    q = quote(p.name if p else product)
    return data, {"type": "partners", "title": ("Sotuvchilar" if side != "buyers" else "Xaridorlar") + " · Bozor",
                  "rows": card_rows, "source": "bozordagi e'lonlar",
                  "link": reverse("market") + f"?tab={'buy' if side == 'buyers' else 'sell'}&q={q}"}


def my_deals(business):
    """Open B2B deals and which ones wait for the owner's answer."""
    from core.models import Deal
    from core.services import market
    from django.db.models import Q
    rows = []
    for d in Deal.objects.filter(Q(buyer=business) | Q(seller=business), status__in=Deal.OPEN)[:15]:
        rows.append({"number": d.number, "title": d.title, "status": d.get_status_display(),
                     "with": market.display_name(d.other(business)), "role": "xaridor" if d.role(business) == "buyer" else "sotuvchi",
                     "quantity": d.quantity, "price_som": r0(d.unit_price), "your_turn": market.my_turn(d, business)})
    card = {"type": "partners", "title": "Bitimlar", "source": "bozor",
            "rows": [{"name": f"{r['number']} · {r['title']}", "pct": None,
                      "sub": f"{r['with']} · {r['status']}" + (" · javobingiz kerak" if r["your_turn"] else ""),
                      "connected": r["your_turn"]} for r in rows[:6]], "link": reverse("deals")}
    return {"open_deals": rows, "waiting_for_you": sum(1 for r in rows if r["your_turn"])}, card


def prepare_listing(business, product, quantity=None, kind="sell"):
    """Pre-fill a listing form for the owner to check and publish. Nothing is published by this tool."""
    p = find_product(business, product)
    if not p:
        return {"prepared": False, "error": "mahsulot topilmadi"}, None
    kind = "buy" if kind == "buy" else "sell"
    qty = int(quantity) if quantity else (p.stock_quantity if kind == "sell" else 0)
    url = reverse("listing_create") + f"?product={p.pk}&kind={kind}" + (f"&qty={qty}" if qty else "")
    return ({"prepared": True, "published": False, "product": p.name, "quantity": qty,
             "next_step": "Egasi formani tekshirib, 'E'lonni joylash' tugmasini bosishi kerak"},
            {"type": "stats", "title": f"E'lon qoralamasi · {p.name}",
             "items": [{"label": "Miqdor", "value": qty, "fmt": "int"},
                       {"label": "Tannarx", "value": r0(p.purchase_cost), "fmt": "som"}],
             "source": "hali joylanmagan — tekshirib joylang", "link": url})


# ------------------------------------------------------------------ registry

TOOLS = [
    {"name": "get_overview", "fn": get_overview,
     "description": "Revenue, gross profit, margin, orders, average check and change vs the previous period for the shop.",
     "parameters": {"type": "object", "properties": {"period": {"type": "string", "enum": PERIOD_ENUM}}}},
    {"name": "inventory_summary", "fn": inventory_summary,
     "description": "Goods on the shelf now: total value at selling price and at cost (money tied up), units, "
                    "out-of-stock and low-stock products, and which products hold the most money. "
                    "Use for questions like 'how much stock do we have', 'qancha tovarimiz bor', 'omborda qancha pul turibdi'.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "top_products", "fn": top_products,
     "description": "Rank products by revenue, gross profit or units sold in a period. Use order=bottom for the weakest products.",
     "parameters": {"type": "object", "properties": {
         "period": {"type": "string", "enum": PERIOD_ENUM},
         "metric": {"type": "string", "enum": ["revenue", "profit", "units"]},
         "order": {"type": "string", "enum": ["top", "bottom"]},
         "limit": {"type": "integer"}}}},
    {"name": "product_details", "fn": product_details,
     "description": "Stock, days of stock left, last 30 days sales, margin and 30-day demand forecast for one product (fuzzy name, SKU or barcode).",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}},
    {"name": "forecast_summary", "fn": forecast_summary,
     "description": "Expected revenue and gross profit for the next 30 days with an 80% range and per-product unit forecasts.",
     "parameters": {"type": "object", "properties": {"limit": {"type": "integer"}}}},
    {"name": "list_recommendations", "fn": list_recommendations,
     "description": "Open, metric-based recommendations: reorder quantities, low stock, growth, decline, dead stock, overstock, low margin, lost sales.",
     "parameters": {"type": "object", "properties": {"kind": {"type": "string", "enum": [
         "reorder", "low_stock", "growing", "declining", "dead_stock", "overstock", "low_margin", "lost_sales"]}}}},
    {"name": "explain_sales_change", "fn": explain_sales_change,
     "description": "Explain why revenue changed versus the previous period: which products added or lost the most revenue.",
     "parameters": {"type": "object", "properties": {"period": {"type": "string", "enum": ["7d", "30d", "6m"]}}}},
    {"name": "compare_to_peers", "fn": compare_to_peers,
     "description": "Anonymous comparison with similar shops in the region: rank and percentile on growth, margin, average check, stock turnover.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "partner_moves", "fn": partner_moves,
     "description": "Which partner can take slow-moving or excess stock (buy it, or accept a return/swap) and which partner "
                    "can supply products that are running out. Use for 'sekin sotilayotgan tovarni nima qilay', "
                    "'ortiqcha zaxira', 'kimga sotsam bo'ladi'.",
     "parameters": {"type": "object", "properties": {"limit": {"type": "integer"}}}},
    {"name": "market_search", "fn": market_search,
     "description": "Search the in-app B2B market (Bozor). side=sellers: businesses selling this product, ranked by match, "
                    "price, quantity, delivery and completed deals, with reasons. side=buyers: businesses that want it, "
                    "with a suggested split of `quantity`. Use for buying what runs out, comparing prices, or selling excess.",
     "parameters": {"type": "object", "properties": {
         "product": {"type": "string"}, "side": {"type": "string", "enum": ["sellers", "buyers"]},
         "quantity": {"type": "integer"}}, "required": ["product"]}},
    {"name": "my_deals", "fn": my_deals,
     "description": "The owner's open B2B deals (offers, agreed, shipped) and which wait for their answer.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "prepare_listing", "fn": prepare_listing,
     "description": "Pre-fill a market listing (sell excess, or a buy request) for the owner to review. Does NOT publish; "
                    "tell the owner to open the card and press the publish button.",
     "parameters": {"type": "object", "properties": {
         "product": {"type": "string"}, "quantity": {"type": "integer"}, "kind": {"type": "string", "enum": ["sell", "buy"]}},
         "required": ["product"]}},
    {"name": "find_suppliers", "fn": find_suppliers,
     "description": "Suppliers and wholesalers from the partner network that offer a product type.",
     "parameters": {"type": "object", "properties": {"product_query": {"type": "string"}}}},
    {"name": "draft_purchase_order", "fn": draft_purchase_order,
     "description": "Create a DRAFT purchase order. Without items it uses the current reorder recommendations. "
                    "The owner must review and approve it in the app; nothing is sent or paid.",
     "parameters": {"type": "object", "properties": {
         "items": {"type": "array", "items": {"type": "object", "properties": {
             "product": {"type": "string"}, "quantity": {"type": "integer"}}, "required": ["product", "quantity"]}},
         "note": {"type": "string"}}}},
]
BY_NAME = {t["name"]: t for t in TOOLS}


def declarations():
    return [{k: t[k] for k in ("name", "description", "parameters")} for t in TOOLS]


def run(business, name, args):
    tool = BY_NAME.get(name)
    if not tool:
        return {"error": f"unknown tool {name}"}, None
    allowed = set(tool["parameters"].get("properties", {}))
    clean = {k: v for k, v in (args or {}).items() if k in allowed}
    try:
        return tool["fn"](business, **clean)
    except Exception as e:  # a tool failure must not break the conversation
        import logging
        logging.getLogger("core").exception("Tool %s failed", name)
        return {"error": f"{type(e).__name__}"}, None
