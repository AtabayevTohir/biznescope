"""Recommendation engine. Every message is built from calculated metrics; nothing is canned text
without a number behind it."""
import math
from datetime import timedelta

from django.db.models import Sum

from core.models import Forecast, Recommendation, StockoutDay
from core.services.analytics import product_metrics, today
from core.services.forecasting import Z80, realized_price, run_forecasts


def fmt(n):
    return f"{int(round(n)):,}".replace(",", " ")


def generate(business):
    run_forecasts(business)
    metrics = product_metrics(business, 30)
    fcs = {f.product_id: f for f in Forecast.objects.filter(business=business)}
    lead = business.lead_time_days
    cycle = business.order_cycle_days
    recs = []

    for p in business.products.filter(is_active=True):
        m = metrics.get(p.id, {})
        f = fcs.get(p.id)
        price = realized_price(p)
        cost = float(p.purchase_cost)
        daily_fc = (f.qty / f.horizon_days) if f and f.horizon_days else m.get("daily", 0)
        days_left = m.get("days_left") if daily_fc > 0 else None  # forecast-based runway, same as every page
        base = {"stock": p.stock_quantity, "daily_forecast": round(daily_fc, 2),
                "days_left": None if days_left is None else round(days_left, 1)}

        # 1. Reorder: stock will not cover lead time + safety buffer
        if f and f.confidence != "none" and daily_fc > 0:
            sd_daily = (f.qty_high - f.qty) / (Z80 * math.sqrt(f.horizon_days)) if f.qty_high > f.qty else 0
            safety = 1.65 * sd_daily * math.sqrt(lead)  # ~95% service level over the lead time
            need_until_next = daily_fc * (lead + cycle) + safety
            order_qty = math.ceil(need_until_next - p.stock_quantity)
            if days_left is not None and days_left < lead + min(7, cycle) and order_qty > 0:
                spread = Z80 * sd_daily * math.sqrt(lead + cycle)
                lo = max(1, math.ceil(order_qty - spread))
                hi = math.ceil(order_qty + spread)
                urgent = days_left < lead
                recs.append(dict(
                    product=p, kind="reorder", priority=1 if urgent else 2,
                    title=f"{p.name}: {lo}–{hi} {p.unit} buyurtma bering",
                    detail=(f"Qoldiq {p.stock_quantity} {p.unit}, kuniga taxminan {daily_fc:.1f} {p.unit} sotilmoqda — "
                            f"taxminan {days_left:.0f} kunga yetadi. Yetkazib berish {lead} kun, keyingi buyurtmagacha {cycle} kun"
                            + (", ya'ni mol kelguncha tugab qolishi mumkin." if urgent else ".")),
                    action=f"Tavsiya: {order_qty} {p.unit} (oraliq {lo}–{hi})",
                    impact=order_qty * (price - cost),
                    metrics={**base, "order_qty": order_qty, "range": [lo, hi], "lead": lead, "cycle": cycle}))
        elif p.stock_quantity <= p.min_stock and p.stock_quantity >= 0:
            recs.append(dict(
                product=p, kind="low_stock", priority=2,
                title=f"{p.name}: qoldiq minimal darajadan past",
                detail=f"Omborda {p.stock_quantity} {p.unit} qoldi, belgilangan minimum {p.min_stock} {p.unit}.",
                action="Qoldiqni tekshiring yoki minimumni o'zgartiring",
                impact=p.min_stock * (price - cost), metrics=base))

        # 2. Trend up / down (needs meaningful volume)
        cur, prev = m.get("qty_30", 0), m.get("qty_prev_30", 0)
        has_reorder = any(r["product"] is p and r["kind"] == "reorder" for r in recs)
        if prev >= 10 and cur > prev * 1.2 and not has_reorder:
            change = (cur - prev) / prev * 100
            recs.append(dict(
                product=p, kind="growing", priority=2,
                title=f"{p.name} savdosi {change:.0f}% o'sdi",
                detail=f"So'nggi 30 kunda {cur} {p.unit} sotildi, oldingi 30 kunda {prev} {p.unit}. "
                       f"Qoldiq {p.stock_quantity} {p.unit}" +
                       (f", taxminan {days_left:.0f} kunga yetadi." if days_left else "."),
                action="Ombordagi qoldiqni va narxni ko'rib chiqing",
                impact=(cur - prev) * (price - cost), metrics={**base, "qty_30": cur, "qty_prev_30": prev}))
        elif prev >= 10 and cur < prev * 0.75:
            change = (prev - cur) / prev * 100
            recs.append(dict(
                product=p, kind="declining", priority=2,
                title=f"{p.name} savdosi {change:.0f}% pasaydi",
                detail=f"So'nggi 30 kunda {cur} {p.unit}, oldingi 30 kunda {prev} {p.unit}. "
                       f"Omborda {fmt(p.stock_quantity * cost)} so'mlik mol turibdi.",
                action="Chegirma, joylashuv yoki marketingni ko'rib chiqing; qayta buyurtmani kamaytiring",
                impact=(prev - cur) * (price - cost), metrics={**base, "qty_30": cur, "qty_prev_30": prev}))

        # 3. Dead stock: no sales for 30+ days while capital is tied up
        last = m.get("last_sale")
        idle = (today() - last).days if last else None
        if p.stock_quantity > 0 and (idle is None or idle >= 30):
            tied = p.stock_quantity * cost
            recs.append(dict(
                product=p, kind="dead_stock", priority=1 if tied > 1_000_000 else 3,
                title=f"{p.name}: {idle or 'hech qachon'}{' kun' if idle else ''} sotilmagan",
                detail=f"Omborda {p.stock_quantity} {p.unit} ({fmt(tied)} so'm) harakatsiz turibdi.",
                action="Chegirma bilan soting yoki yetkazib beruvchiga qaytaring",
                impact=tied, metrics={**base, "idle_days": idle}))
        # 4. Overstock
        elif days_left is not None and days_left > 120 and p.stock_quantity * cost > 500_000:
            excess = p.stock_quantity - daily_fc * 60
            recs.append(dict(
                product=p, kind="overstock", priority=3,
                title=f"{p.name}: zaxira {days_left:.0f} kunga yetadi",
                detail=f"Joriy sotuv tezligida {p.stock_quantity} {p.unit} uchun {days_left:.0f} kun kerak. "
                       f"Taxminan {excess:.0f} {p.unit} ({fmt(excess * cost)} so'm) ortiqcha.",
                action="Keyingi buyurtmani to'xtatib turing",
                impact=excess * cost, metrics=base))

        # 5. Low margin
        if p.margin_pct < 15 and cur > 0:
            recs.append(dict(
                product=p, kind="low_margin", priority=3,
                title=f"{p.name}: marja atigi {p.margin_pct:.0f}%",
                detail=f"Narx {fmt(p.selling_price)} so'm, tannarx {fmt(cost)} so'm. "
                       f"30 kunda {cur} {p.unit} sotildi, foyda {fmt(cur * (price - cost))} so'm.",
                action="Narxni yoki yetkazib beruvchini qayta ko'rib chiqing",
                impact=cur * float(p.selling_price) * 0.05, metrics={**base, "margin": round(p.margin_pct, 1)}))

        # 6. Lost sales from stockouts in the last 60 days
        so = StockoutDay.objects.filter(product=p, date__gte=today() - timedelta(days=60)).count()
        if so >= 3 and daily_fc > 0:
            lost = so * daily_fc * price
            recs.append(dict(
                product=p, kind="lost_sales", priority=2,
                title=f"{p.name}: {so} kun tovar bo'lmagan",
                detail=f"So'nggi 60 kunda {so} kun qoldiq nolga tushgan. Taxminan {so * daily_fc:.0f} {p.unit} "
                       f"({fmt(lost)} so'm) savdo boy berilgan.",
                action="Minimal qoldiqni oshiring",
                impact=lost, metrics={**base, "stockout_days": so}))

    # Attach a partner move where the partner network has one (sell / return slow stock, buy what runs out)
    from core.services.partner_advice import Advisor
    adv = Advisor(business)
    for r in recs:
        a = None
        if r["kind"] in ("dead_stock", "overstock"):
            a = adv.for_slow(r["product"])
        elif r["kind"] in ("reorder", "low_stock", "lost_sales"):
            a = adv.for_low(r["product"])
        if a:
            r["metrics"] = {**r["metrics"], "partner": {"id": a["partner"].pk, "name": a["partner"].display_name,
                                                        "kind": a["kind"], "text": a["text"], "connected": a["connected"]}}
            if r["kind"] in ("dead_stock", "overstock"):
                r["action"] = a["text"]

    Recommendation.objects.filter(business=business, is_done=False).delete()
    objs = [Recommendation(business=business, **{**r, "impact": max(0, round(r["impact"]))}) for r in recs]
    Recommendation.objects.bulk_create(objs)
    return objs
