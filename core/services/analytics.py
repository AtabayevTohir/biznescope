"""Dashboard metrics. Every figure is computed from the database."""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, F, Max, Sum
from django.utils import timezone

from core.models import Expense, Product, Sale

PERIODS = [
    ("today", "Bugun", 1),
    ("7d", "7 kun", 7),
    ("30d", "30 kun", 30),
    ("6m", "6 oy", 182),
    ("all", "Hammasi", None),
]


def today():
    return timezone.localdate()


def period_range(business, code):
    """Return (start, end, previous_start, previous_end, label)."""
    end = today()
    days = dict((c, d) for c, _, d in PERIODS).get(code, 30)
    label = dict((c, l) for c, l, _ in PERIODS).get(code, "30 kun")
    if days is None:
        first = business.sales.order_by("date").values_list("date", flat=True).first() or end
        return first, end, None, None, label
    start = end - timedelta(days=days - 1)
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)
    return start, end, prev_start, prev_end, label


def _totals(qs):
    agg = qs.aggregate(rev=Sum("total_revenue"), cost=Sum("total_cost"), qty=Sum("quantity"),
                       lines=Count("id"), orders=Count("order_ref", distinct=True))
    return {k: (v or 0) for k, v in agg.items()}


def pct_change(cur, prev):
    if not prev:
        return None
    return float((Decimal(cur) - Decimal(prev)) / Decimal(prev) * 100)


def dashboard(business, code="30d"):
    start, end, pstart, pend, label = period_range(business, code)
    sales = business.sales.filter(date__range=(start, end))
    cur = _totals(sales)
    prev = _totals(business.sales.filter(date__range=(pstart, pend))) if pstart else None

    expenses_qs = Expense.objects.filter(business=business, date__range=(start, end))
    expenses = expenses_qs.aggregate(s=Sum("amount"))["s"] or Decimal(0)
    has_expenses = Expense.objects.filter(business=business).exists()
    gross = Decimal(cur["rev"]) - Decimal(cur["cost"])
    orders = cur["orders"] or cur["lines"]

    by_product = list(
        sales.values("product_id", "product__name", "product__category")
        .annotate(qty=Sum("quantity"), rev=Sum("total_revenue"), cost=Sum("total_cost"))
        .order_by("-rev")
    )
    best = by_product[0] if by_product else None

    # Slow movers: active products with stock whose sales in the period are lowest relative to stock
    sold = {p["product_id"]: p["qty"] for p in by_product}
    slow = []
    for p in business.products.filter(is_active=True, stock_quantity__gt=0):
        q = sold.get(p.id, 0)
        slow.append((q, -p.stock_value, p))
    slow.sort(key=lambda t: (t[0], t[1]))
    slow_movers = [{"product": p, "qty": q} for q, _, p in slow[:4]]

    cat_rows = list(sales.values("product__category").annotate(rev=Sum("total_revenue")).order_by("-rev"))
    cat_total = sum(float(c["rev"]) for c in cat_rows) or 1
    categories = [{"name": c["product__category"], "rev": c["rev"], "share": float(c["rev"]) / cat_total * 100}
                  for c in cat_rows]

    return {
        "period": code, "period_label": label, "start": start, "end": end,
        "revenue": cur["rev"], "cost": cur["cost"], "gross_profit": gross,
        "gross_margin": float(gross / Decimal(cur["rev"]) * 100) if cur["rev"] else 0,
        "expenses": expenses, "has_expenses": has_expenses,
        "net_profit": gross - expenses if has_expenses else None,
        "orders": orders, "units": cur["qty"],
        "aov": (Decimal(cur["rev"]) / orders) if orders else 0,
        "product_count": business.products.filter(is_active=True).count(),
        "growth": pct_change(cur["rev"], prev["rev"]) if prev else None,
        "profit_growth": pct_change(gross, Decimal(prev["rev"]) - Decimal(prev["cost"])) if prev else None,
        "orders_growth": pct_change(orders, prev["orders"] or prev["lines"]) if prev else None,
        "best": best, "top_products": by_product[:5], "slow_movers": slow_movers,
        "categories": categories,
        "recent": business.sales.select_related("product")[:6],
    }


def revenue_series(business, code="30d"):
    """Chart data for the selected period, bucketed by day, week or month."""
    start, end, *_ = period_range(business, code)
    days = (end - start).days + 1
    qs = business.sales.filter(date__range=(start, end))
    step = "day" if days <= 62 else "week" if days <= 400 else "month"
    daily = qs.values("date").annotate(rev=Sum("total_revenue"), cost=Sum("total_cost"),
                                       orders=Count("order_ref", distinct=True)).order_by("date")
    data = {}
    for r in daily:
        d = r["date"]
        if step == "week":
            d = d - timedelta(days=d.weekday())
        elif step == "month":
            d = d.replace(day=1)
        cur = data.setdefault(d, {"rev": 0, "cost": 0, "orders": 0})
        cur["rev"] += r["rev"]
        cur["cost"] += r["cost"]
        cur["orders"] += r["orders"]
    labels, rev, profit, orders = [], [], [], []
    if step == "day":
        d = start
        while d <= end:
            r = data.get(d)
            labels.append(d.isoformat())
            rev.append(float(r["rev"]) if r else 0)
            profit.append(float(r["rev"] - r["cost"]) if r else 0)
            orders.append(r["orders"] if r else 0)
            d += timedelta(days=1)
    else:
        for key, r in sorted(data.items()):
            labels.append(key.isoformat())
            rev.append(float(r["rev"]))
            profit.append(float(r["rev"] - r["cost"]))
            orders.append(r["orders"])
    return {"labels": labels, "revenue": rev, "profit": profit, "orders": orders, "step": step}


def _runway(stock, daily_fc, fallback_daily, start):
    """Days until stock runs out: walk the day-by-day forecast (so weekends sell faster), then continue at the
    forecast's average pace. Returns (days, date) or (None, None) when nothing sells."""
    if stock <= 0:
        return 0.0, start
    days_list = [max(0.0, float(x)) for x in (daily_fc or [])]
    pace = (sum(days_list) / len(days_list)) if days_list else fallback_daily
    if pace <= 0:
        return None, None
    left = float(stock)
    for i, q in enumerate(days_list):
        if q >= left:
            days = i + (left / q if q else 0)
            return days, start + timedelta(days=int(days))
        left -= q
    days = len(days_list) + left / pace
    return days, start + timedelta(days=min(int(days), 3650))


def product_metrics(business, window=30):
    """Per-product velocity and stock runway, shared by every page and the recommendations.

    Runway ("X kun qoldi") uses the product's own demand forecast when there is one, so a product that sells
    more on weekends or is growing runs out sooner than a flat average says. Without a forecast it falls back
    to average sales per day on days the product was actually in stock (sold-out days are not zero demand).
    A slow/fast range comes from the forecast's 80% range.
    """
    from core.models import Forecast, StockoutDay
    end = today()
    start = end - timedelta(days=window - 1)
    prev_start = start - timedelta(days=window)
    cur = dict(business.sales.filter(date__range=(start, end)).values_list("product_id").annotate(q=Sum("quantity")))
    prev = dict(business.sales.filter(date__range=(prev_start, start - timedelta(days=1)))
                .values_list("product_id").annotate(q=Sum("quantity")))
    last = dict(business.sales.values_list("product_id").annotate(d=Max("date")))
    out_days = {}
    for pid in StockoutDay.objects.filter(product__business=business, date__range=(start, end)).values_list("product_id", flat=True):
        out_days[pid] = out_days.get(pid, 0) + 1
    fcs = {f.product_id: f for f in Forecast.objects.filter(business=business)}
    out = {}
    for p in business.products.all():
        q = cur.get(p.id, 0) or 0
        in_stock_days = max(1, window - out_days.get(p.id, 0))
        daily = q / in_stock_days
        f = fcs.get(p.id)
        daily_fc = f.daily if f and f.daily and f.qty > 0 else None
        days, runs_out = _runway(p.stock_quantity, daily_fc, daily, end)
        fast = slow = None
        if daily_fc and days is not None and f.qty > 0:
            # same shape, scaled to the high / low end of the forecast range
            fast = _runway(p.stock_quantity, [x * f.qty_high / f.qty for x in daily_fc], daily, end)[0] if f.qty_high > 0 else None
            slow = _runway(p.stock_quantity, [x * f.qty_low / f.qty for x in daily_fc], daily, end)[0] if f.qty_low > 0 else None
        out[p.id] = {
            "qty_30": q, "qty_prev_30": prev.get(p.id, 0) or 0, "daily": daily,
            "daily_forecast": (f.qty / f.horizon_days) if daily_fc else daily,
            "days_left": days, "runs_out": runs_out, "days_fast": fast, "days_slow": slow,
            "runway_basis": "prognoz" if daily_fc else ("o'rtacha" if daily > 0 else None),
            "last_sale": last.get(p.id),
        }
    return out
