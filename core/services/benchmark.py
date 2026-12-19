"""Regional benchmarking and partner matching."""
from datetime import timedelta

import numpy as np
from django.db.models import Sum

from core.models import Benchmark, PartnerProfile, PartnershipRequest
from core.services.analytics import today

MIN_PEERS = 5  # never show a comparison group smaller than this (k-anonymity)

METRICS = [
    ("sales_growth", "Savdo o'sishi", "%", "So'nggi 30 kun oldingi 30 kunga nisbatan"),
    ("gross_margin", "Yalpi marja", "%", "Yalpi foyda / tushum, so'nggi 90 kun"),
    ("avg_order_value", "O'rtacha chek", "so'm", "Tushum / buyurtmalar soni, so'nggi 90 kun"),
    ("inventory_turnover", "Zaxira aylanmasi", "x/yil", "Yillik tannarx / ombordagi mol qiymati"),
]


def own_metrics(business):
    end = today()
    s30 = business.sales.filter(date__gt=end - timedelta(days=30))
    p30 = business.sales.filter(date__gt=end - timedelta(days=60), date__lte=end - timedelta(days=30))
    s90 = business.sales.filter(date__gt=end - timedelta(days=90))
    r30 = float(s30.aggregate(s=Sum("total_revenue"))["s"] or 0)
    rp = float(p30.aggregate(s=Sum("total_revenue"))["s"] or 0)
    a90 = s90.aggregate(r=Sum("total_revenue"), c=Sum("total_cost"))
    rev90, cost90 = float(a90["r"] or 0), float(a90["c"] or 0)
    orders = s90.values("order_ref").distinct().count() or s90.count()
    stock_value = sum(float(p.stock_value) for p in business.products.filter(is_active=True))
    return {
        "sales_growth": (r30 - rp) / rp * 100 if rp else 0.0,
        "gross_margin": (rev90 - cost90) / rev90 * 100 if rev90 else 0.0,
        "avg_order_value": rev90 / orders if orders else 0.0,
        "inventory_turnover": (cost90 * 365 / 90) / stock_value if stock_value else 0.0,
    }


def percentile(values, x):
    values = np.asarray(values, dtype=float)
    return float((values < x).mean() * 100 + (values == x).mean() * 50)


def ranking(business):
    peers = Benchmark.objects.filter(business_type=business.business_type, region=business.region)
    n = peers.count()
    own = own_metrics(business)
    if n < MIN_PEERS:
        return {"enough": False, "peers": n, "own": own, "min_peers": MIN_PEERS}
    rows, pcts = [], []
    for key, label, unit, hint in METRICS:
        vals = list(peers.values_list(key, flat=True))
        pct = percentile(vals, own[key])
        pcts.append(pct)
        q = np.percentile(vals, [10, 25, 50, 75, 90])
        lo, hi = min(min(vals), own[key]), max(max(vals), own[key])
        span = (hi - lo) or 1
        rows.append({"key": key, "label": label, "unit": unit, "hint": hint, "own": own[key],
                     "median": float(q[2]), "p25": float(q[1]), "p75": float(q[3]), "pct": pct,
                     "pos": (own[key] - lo) / span * 100,
                     "q25pos": (q[1] - lo) / span * 100, "q75pos": (q[3] - lo) / span * 100,
                     "medpos": (q[2] - lo) / span * 100})
    score = float(np.mean(pcts))
    # rank among peers by composite score: count peers with lower composite
    composite = []
    for p in peers:
        ps = [percentile(list(peers.values_list(k, flat=True)), getattr(p, k)) for k, *_ in METRICS]
        composite.append(np.mean(ps))
    rank = 1 + sum(1 for c in composite if c > score)
    return {"enough": True, "peers": n, "rows": rows, "score": score, "rank": rank, "total": n + 1,
            "synthetic": peers.filter(is_synthetic=True).exists(), "own": own}


# ---------------- partner matching

ROLE_FIT = {  # how well a counterpart role fits what I look for
    ("supplier", "wholesaler"): 1.0, ("supplier", "manufacturer"): 1.0, ("supplier", "retailer"): 0.3,
    ("buyer", "retailer"): 1.0, ("buyer", "wholesaler"): 0.6, ("buyer", "manufacturer"): 0.2,
}


def ensure_profile(business):
    prof, _ = PartnerProfile.objects.get_or_create(
        business=business,
        defaults=dict(display_name=business.name, business_type=business.business_type, region=business.region,
                      role="retailer", contact_phone=business.phone, contact_name=business.owner.get_full_name()
                      or business.owner.username))
    return prof


def match_score(me, other):
    my_needs, my_offers = PartnerProfile.tags(me.needs), PartnerProfile.tags(me.offers)
    their_offers, their_needs = PartnerProfile.tags(other.offers), PartnerProfile.tags(other.needs)
    supply = my_needs & their_offers
    demand = my_offers & their_needs
    s_supply = len(supply) / len(my_needs) if my_needs else 0
    s_demand = len(demand) / len(my_offers) if my_offers else 0
    if me.preference == "supplier":
        core = s_supply
        role = ROLE_FIT.get(("supplier", other.role), 0.5)
    elif me.preference == "buyer":
        core = s_demand
        role = ROLE_FIT.get(("buyer", other.role), 0.5)
    else:
        core = max(s_supply, s_demand) * 0.8 + min(s_supply, s_demand) * 0.2
        role = 1.0
    region = 1.0 if other.region == me.region else 0.4
    category = 1.0 if other.business_type == me.business_type else 0.6
    score = core * 0.6 + role * 0.15 + region * 0.15 + category * 0.10
    reasons = []
    if supply:
        reasons.append("Sizga kerak: " + ", ".join(sorted(supply)))
    if demand:
        reasons.append("Ularga kerak: " + ", ".join(sorted(demand)))
    if other.region == me.region:
        reasons.append("Bir hududda")
    return score, reasons, supply, demand


def matches(business, limit=12):
    me = ensure_profile(business)
    out = []
    for other in PartnerProfile.objects.exclude(pk=me.pk):
        score, reasons, supply, demand = match_score(me, other)
        if not (supply or demand):
            continue
        req_out = PartnershipRequest.objects.filter(from_profile=me, to_profile=other).first()
        req_in = PartnershipRequest.objects.filter(from_profile=other, to_profile=me).first()
        connected = (req_out and req_out.status == "accepted") or (req_in and req_in.status == "accepted")
        out.append({"profile": other, "score": round(score * 100), "reasons": reasons,
                    "sent": req_out, "incoming": req_in, "connected": bool(connected)})
    out.sort(key=lambda r: -r["score"])
    return me, out[:limit]
