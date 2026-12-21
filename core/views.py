import csv
import math
from datetime import timedelta
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .forms import (BusinessForm, ExpenseForm, ImportForm, PartnerProfileForm, ProductForm, RegisterForm,
                    RestockForm, SaleForm)
from .models import Business, Expense, Forecast, PartnerProfile, PartnershipRequest, Product, Recommendation, Sale
from .services import analytics, benchmark, forecasting, importers, recommendations
from .security import csv_safe, safe_next
from .services.sales import StockError, delete_sale, record_order, restock

import logging

log = logging.getLogger("core")


def business_required(view):
    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        b = getattr(request.user, "business", None)
        if b is None:
            b = Business.objects.create(owner=request.user, name=f"{request.user.username} do'koni")
        request.business = b
        return view(request, *args, **kwargs)
    return wrapper


def parse_date_safe(value):
    from django.utils.dateparse import parse_date
    try:
        return parse_date(value)
    except ValueError:
        return None


# ---------------------------------------------------------------- public

def landing(request):
    return render(request, "core/landing.html", {"plans": settings.PLANS})


def register(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save(commit=False)
        user.first_name = form.cleaned_data["first_name"]
        user.save()
        Business.objects.create(owner=user, name=form.cleaned_data["business_name"],
                                business_type=form.cleaned_data["business_type"], region=form.cleaned_data["region"])
        login(request, user)
        messages.success(request, "Do'koningiz yaratildi. Birinchi mahsulotni qo'shing yoki CSV yuklang")
        return redirect("onboarding")
    return render(request, "core/auth/register.html", {"form": form})


@business_required
def onboarding(request):
    return render(request, "core/onboarding.html", {"has_products": request.business.products.exists()})


# ---------------------------------------------------------------- dashboard

@business_required
def dashboard(request):
    period = request.GET.get("period", "30d")
    if period not in dict((c, l) for c, l, _ in analytics.PERIODS):
        period = "30d"
    b = request.business
    data = analytics.dashboard(b, period)
    # The chart follows the period: short periods show a few weeks so the trend is visible, long ones the whole span.
    first_sale = b.sales.order_by("date").values_list("date", flat=True).first()
    all_days = (analytics.today() - first_sale).days if first_sale else 90
    hist_days, smooth_w = {"today": (14, 1), "7d": (14, 1), "30d": (30, 3), "6m": (182, 7),
                           "all": (min(all_days, 730), 14)}.get(period, (90, 7))
    outlook = forecasting.business_outlook(b, history_days=hist_days)  # refreshes stale forecasts first
    pm = analytics.product_metrics(b)
    series = analytics.revenue_series(b, period)
    lead = b.lead_time_days

    # Stock runway: products that will run out first, plus the ones already sold out
    runway_rows, sold_out = [], 0
    for p in b.products.filter(is_active=True):
        m = pm.get(p.id, {})
        if p.stock_quantity <= 0:
            sold_out += 1
            continue
        if m.get("days_left") is None:
            continue
        runway_rows.append({"p": p, "m": m, "urgent": m["days_left"] < lead, "near": m["days_left"] < lead + 7})
    runway_rows.sort(key=lambda r: r["m"]["days_left"])
    at_risk = sum(1 for r in runway_rows if r["near"])

    # One plain-language takeaway, built from the numbers (no AI call on every page view)
    conf = None if outlook["wmape"] is None else max(0, round(100 - outlook["wmape"] * 100))
    first = runway_rows[0] if runway_rows and runway_rows[0]["near"] else None
    insight = {"forecast": outlook["revenue"], "conf": conf, "first": first,
               "trend": None if not data["revenue"] else (outlook["revenue"] / float(data["revenue"]) * 30 /
                                                          max(1, (data["end"] - data["start"]).days + 1) - 1) * 100}
    def spark(xs, n=14):
        xs = [float(x) for x in xs][-n:]
        return xs if len(xs) >= 2 and any(xs) else []
    sparks = {"revenue": spark(series["revenue"]), "profit": spark(series["profit"]), "orders": spark(series["orders"]),
              "forecast": spark([x for x in outlook["chart"]["forecast"] if x is not None])}
    # Partner moves: who can take slow stock off our hands, who can refill what is running out
    from core.services.partner_advice import Advisor
    adv = Advisor(b)
    slow = []
    for p in b.products.filter(is_active=True, stock_quantity__gt=0):
        m = pm.get(p.id, {})
        dl = m.get("days_left")
        if dl is None or dl > 90:
            tied = float(p.stock_quantity * p.purchase_cost)
            if tied < 100_000:
                continue
            slow.append({"p": p, "m": m, "tied": tied, "idle": dl is None,
                         "advice": adv.for_slow(p)})
    slow.sort(key=lambda r: -r["tied"])
    low = [{"p": r["p"], "m": r["m"], "advice": adv.for_low(r["p"])} for r in runway_rows if r["near"]]
    from urllib.parse import quote
    for kind, rows in (("slow", slow[:3]), ("low", low[:3])):
        for r in rows:
            a, p = r["advice"], r["p"]
            if not a:
                continue
            if kind == "slow":
                r["msg"] = (f"Assalomu alaykum, {a['partner'].display_name}. Bizda {p.name} bor: {p.stock_quantity} {p.unit}. "
                            f"Sizga kerak bo'lsa, narxini kelishamiz. — {b.name}")
            else:
                r["msg"] = (f"Assalomu alaykum, {a['partner'].display_name}. Bizga {p.name} kerak. "
                            f"Narx va yetkazish muddatini yozib yuboring. — {b.name}")
            r["tg"] = "https://t.me/share/url?url=" + quote(" ") + "&text=" + quote(r["msg"])
    partner_moves = {"slow": slow[:3], "low": low[:3]}

    # "Bugun nima qilish kerak": at most four plain tasks, each with one button
    from .services import market as mk
    tasks = []
    for r in runway_rows[:2]:
        if not r["near"]:
            break
        p, m = r["p"], r["m"]
        need = max(1, math.ceil((m.get("daily_forecast") or 0) * (lead + b.order_cycle_days) - p.stock_quantity))
        dl = m["days_left"]
        tasks.append({"tone": "red" if r["urgent"] else "amber", "icon": "package-x",
                      "title": f"{p.name} {'bugun' if dl < 1 else str(round(dl)) + ' kunda'} tugaydi",
                      "text": f"Mol kelishiga {lead} kun. Taxminan {need} {p.unit} buyurtma bering",
                      "cta": "Buyurtma tayyorlash", "post": reverse("po_create"),
                      "alt": "Bozordan topish", "alt_link": reverse("market") + "?tab=sell&q=" + p.name})
    waiting = len(mk.needs_action(b))
    if waiting:
        tasks.append({"tone": "blue", "icon": "handshake", "title": f"{waiting} ta bitim javobingizni kutmoqda",
                      "text": "Bozordagi taklif yoki xabarlar", "cta": "Ko'rish", "link": reverse("deals")})
    if slow:
        r = slow[0]
        a = r["advice"]
        tasks.append({"tone": "amber", "icon": "package-open",
                      "title": f"{r['p'].name}: {r['tied'] / 1e6:.1f} mln so'm muzlab turibdi".replace(".", ","),
                      "text": (a["text"] if a else "Sotilmayapti. Bozorga chiqaring yoki chegirma qiling"),
                      "cta": "Sotuvga chiqarish", "link": reverse("listing_create") + f"?product={r['p'].pk}"})
    if not tasks:
        tasks.append({"tone": "green", "icon": "circle-check", "title": "Bugun shoshilinch ish yo'q",
                      "text": "Zaxira yetarli, ochiq bitim yo'q", "cta": "Maslahatlar", "link": reverse("recommendations")})
    tasks = tasks[:4]
    from core.ai.agent import SUGGESTIONS
    from django.core.cache import cache
    rk_key = f"rank:{b.pk}"
    rank = cache.get(rk_key)
    if rank is None:
        try:
            r = benchmark.ranking(b)
            rank = {"rank": r["rank"], "total": r["total"], "score": round(r["score"])} if r.get("enough") else {}
        except Exception:
            rank = {}
        cache.set(rk_key, rank, 600)
    excess = []
    for p in b.products.filter(is_active=True, stock_quantity__gt=0):
        m = pm.get(p.id, {})
        dl = m.get("days_left")
        if dl is None or dl > 45:
            tied = float(p.stock_quantity * p.purchase_cost)
            if tied >= 50_000:
                excess.append({"p": p, "m": m, "tied": tied, "idle": dl is None})
    excess.sort(key=lambda r: -r["tied"])
    excess_total = sum(r["tied"] for r in excess)
    return render(request, "core/dashboard.html", {
        "rank": rank, "excess": excess[:6], "excess_total": excess_total, "excess_n": len(excess),
        "d": data, "periods": analytics.PERIODS, "period": period, "series": series, "pm": pm,
        "moves": partner_moves, "tasks": tasks, "outlook": outlook, "conf": conf, "hist_days": hist_days, "smooth_w": smooth_w, "runway_rows": runway_rows[:6], "sold_out": sold_out, "at_risk": at_risk,
        "insight": insight, "sparks": sparks, "suggestions": SUGGESTIONS, "last_sale": data["recent"][0] if data["recent"] else None,
        "nav": "dashboard"})


# ---------------------------------------------------------------- products

@business_required
def products(request):
    b = request.business
    qs = b.products.filter(is_active=True)
    q = request.GET.get("q", "").strip()
    cat = request.GET.get("category", "")
    stock = request.GET.get("stock", "")
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(sku__icontains=q) | Q(barcode__icontains=q))
    if cat:
        qs = qs.filter(category=cat)
    pm = analytics.product_metrics(b)
    rows = []
    for p in qs:
        m = pm.get(p.id, {})
        rows.append({"p": p, "m": m})
    if stock == "low":
        rows = [r for r in rows if r["p"].stock_quantity <= r["p"].min_stock or
                (r["m"].get("days_left") is not None and r["m"]["days_left"] < b.lead_time_days + 7)]
    totals = {"value": sum(r["p"].stock_value for r in rows), "units": sum(r["p"].stock_quantity for r in rows)}
    from .services import market
    hints = market.page_hints(b, pm, limit=3) if not (q or cat or stock) else []
    cats = b.products.filter(is_active=True).values_list("category", flat=True).distinct().order_by("category")
    return render(request, "core/products.html", {"rows": rows, "q": q, "category": cat, "categories": cats,
                                                  "stock": stock, "totals": totals, "hints": hints, "nav": "products"})


@business_required
def product_form(request, pk=None):
    b = request.business
    instance = get_object_or_404(Product, pk=pk, business=b) if pk else None
    initial = {"barcode": request.GET.get("barcode", "")} if not pk else None
    form = ProductForm(request.POST or None, instance=instance, business=b, initial=initial)
    if request.method == "POST" and form.is_valid():
        p = form.save(commit=False)
        p.business = b
        p.save()
        messages.success(request, f"{p.name} saqlandi")
        return redirect(safe_next(request, request.POST.get("next"), reverse("products")))
    ai = None
    if instance:
        from .services import market
        ai = market.stock_view(request.business, instance)
    return render(request, "core/product_form.html", {"form": form, "obj": instance, "nav": "products", "ai": ai,
                                                      "next": safe_next(request, request.GET.get("next"), "")})


@business_required
@require_POST
def product_delete(request, pk):
    p = get_object_or_404(Product, pk=pk, business=request.business)
    if p.sales.exists():
        p.is_active = False  # keep history intact
        p.save(update_fields=["is_active"])
        messages.info(request, f"{p.name} arxivlandi (savdo tarixi saqlanadi)")
    else:
        p.delete()
        messages.info(request, f"{p.name} o'chirildi")
    return redirect("products")


@business_required
def product_restock(request, pk):
    p = get_object_or_404(Product, pk=pk, business=request.business)
    form = RestockForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        restock(p, form.cleaned_data["quantity"], analytics.today(), form.cleaned_data["note"])
        messages.success(request, f"{p.name}: +{form.cleaned_data['quantity']} {p.unit} kirim qilindi")
        return redirect("products")
    return render(request, "core/restock.html", {"form": form, "p": p, "nav": "products"})


# ---------------------------------------------------------------- sales

@business_required
def sales(request):
    b = request.business
    qs = b.sales.select_related("product")
    f = {k: request.GET.get(k, "")[:100] for k in ("start", "end", "product", "source", "q")}
    # Validate every filter: malformed input is ignored instead of raising a 500.
    for key in ("start", "end"):
        if f[key] and not parse_date_safe(f[key]):
            f[key] = ""
    if f["product"] and not f["product"].isdigit():
        f["product"] = ""
    if f["source"] not in dict(Sale.SOURCE_CHOICES):
        f["source"] = ""
    if f["start"]:
        qs = qs.filter(date__gte=f["start"])
    if f["end"]:
        qs = qs.filter(date__lte=f["end"])
    if f["product"]:
        qs = qs.filter(product_id=int(f["product"]))
    if f["source"]:
        qs = qs.filter(source=f["source"])
    if f["q"]:
        qs = qs.filter(Q(product__name__icontains=f["q"]) | Q(order_ref__icontains=f["q"]))
    agg = qs.aggregate(rev=Sum("total_revenue"), cost=Sum("total_cost"), qty=Sum("quantity"))
    agg = {k: v or 0 for k, v in agg.items()}
    agg["profit"] = agg["rev"] - agg["cost"]
    page = Paginator(qs, 40).get_page(request.GET.get("page"))
    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "core/sales.html", {
        "page": page, "f": f, "agg": agg, "products": b.products.order_by("name"),
        "sources": Sale.SOURCE_CHOICES, "params": params.urlencode(), "nav": "sales"})


@business_required
def sale_create(request):
    b = request.business
    form = SaleForm(request.POST or None, business=b, initial={"date": analytics.today()})
    if request.method == "POST" and form.is_valid():
        cd = form.cleaned_data
        try:
            record_order(b, [{"product": cd["product"], "quantity": cd["quantity"], "unit_price": cd["unit_price"],
                              "discount_pct": cd["discount_pct"]}], cd["date"], source="manual")
        except StockError as e:
            form.add_error("quantity", str(e))
        else:
            messages.success(request, "Savdo saqlandi, qoldiq yangilandi")
            return redirect("sales")
    return render(request, "core/sale_form.html", {"form": form, "nav": "sales"})


@business_required
def pos(request):
    return render(request, "core/pos.html", {"nav": "pos"})


@business_required
@require_POST
def sale_delete(request, pk):
    s = get_object_or_404(Sale, pk=pk, business=request.business)
    delete_sale(s)
    messages.info(request, "Savdo o'chirildi")
    return redirect(safe_next(request, request.POST.get("next"), reverse("sales")))


@business_required
def import_csv(request):
    form = ImportForm(request.POST or None, request.FILES or None)
    result = None
    if request.method == "POST" and form.is_valid():
        f = form.cleaned_data["file"]
        if f.size > settings.MAX_UPLOAD_MB * 1024 * 1024:
            form.add_error("file", f"Fayl {settings.MAX_UPLOAD_MB} MB dan katta")
        else:
            try:
                result = importers.import_file(request.business, f, reduce_stock=form.cleaned_data["reduce_stock"],
                                               store_filter=form.cleaned_data.get("store") or 1,
                                               shift_to_today=form.cleaned_data["shift_to_today"],
                                               max_rows=settings.MAX_IMPORT_ROWS)
            except Exception:  # malformed file: log details server-side, show a generic message
                log.exception("CSV import failed for business %s", request.business.pk)
                form.add_error("file", "Faylni o'qib bo'lmadi. CSV formati va kodirovkasini tekshiring")
            else:
                if result.imported:
                    forecasting.run_forecasts(request.business)
                    messages.success(request, f"{result.imported} qator import qilindi")
    return render(request, "core/import.html", {"form": form, "result": result, "nav": "import"})


def import_template(request):
    resp = HttpResponse(importers.TEMPLATE_CSV, content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = 'attachment; filename="biznescope_savdo_shablon.csv"'
    return resp


@business_required
def export_sales(request):
    resp = HttpResponse(content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = 'attachment; filename="savdolar.csv"'
    w = csv.writer(resp)
    w.writerow(["date", "sku", "quantity", "unit_price", "discount_pct", "unit_cost", "order_ref", "product_name",
                "category", "barcode"])
    for s in request.business.sales.select_related("product").order_by("date").iterator():
        w.writerow([s.date, csv_safe(s.product.sku), s.quantity, s.unit_price, s.discount_pct, s.unit_cost,
                    csv_safe(s.order_ref), csv_safe(s.product.name), csv_safe(s.product.category),
                    csv_safe(s.product.barcode)])
    return resp


# ---------------------------------------------------------------- forecasting

@business_required
def forecast(request):
    b = request.business
    if request.method == "POST":
        forecasting.run_forecasts(b)
        messages.success(request, "Prognoz qayta hisoblandi")
        return redirect("forecast")
    outlook = forecasting.business_outlook(b)
    pm = analytics.product_metrics(b)
    for r in outlook["rows"]:
        r["stock"] = r["f"].product.stock_quantity
        r["cover"] = r["stock"] - r["f"].qty
    return render(request, "core/forecast.html", {"o": outlook, "labels": forecasting.METHOD_LABELS,
                                                  "pm": pm, "nav": "forecast"})


# ---------------------------------------------------------------- recommendations

@business_required
def recs(request):
    b = request.business
    if request.method == "POST":
        recommendations.generate(b)
        messages.success(request, "Tavsiyalar yangilandi")
        return redirect("recommendations")
    qs = Recommendation.objects.filter(business=b).select_related("product")
    if not qs.exists():
        recommendations.generate(b)
        qs = Recommendation.objects.filter(business=b).select_related("product")
    kind = request.GET.get("kind", "")
    if kind:
        qs = qs.filter(kind=kind)
    counts = {}
    for r in Recommendation.objects.filter(business=b, is_done=False):
        counts[r.kind] = counts.get(r.kind, 0) + 1
    open_qs = Recommendation.objects.filter(business=b, is_done=False)
    po = []
    for r in open_qs.filter(kind="reorder").select_related("product").order_by("priority", "-impact"):
        q = r.metrics.get("order_qty", 0)
        po.append({"r": r, "qty": q, "cost": q * r.product.purchase_cost})
    return render(request, "core/recommendations.html", {
        "items": qs, "kind": kind, "kinds": Recommendation.KIND_CHOICES, "counts": counts, "po": po,
        "po_total": sum(x["cost"] for x in po),
        "impact": open_qs.aggregate(s=Sum("impact"))["s"] or 0, "nav": "recs"})


@business_required
@require_POST
def rec_done(request, pk):
    r = get_object_or_404(Recommendation, pk=pk, business=request.business)
    r.is_done = not r.is_done
    r.save(update_fields=["is_done"])
    return redirect(safe_next(request, request.POST.get("next"), reverse("recommendations")))


# ---------------------------------------------------------------- ranking & matching

@business_required
def ranking(request):
    return render(request, "core/ranking.html", {"r": benchmark.ranking(request.business), "nav": "ranking"})


@business_required
def matching(request):
    b = request.business
    me, items = benchmark.matches(b)
    form = PartnerProfileForm(request.POST or None, instance=me)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Hamkorlik profili yangilandi")
        return redirect("matching")
    incoming = PartnershipRequest.objects.filter(to_profile=me, status="pending").select_related("from_profile")
    return render(request, "core/matching.html", {"me": me, "items": items, "form": form, "incoming": incoming,
                                                  "nav": "matching"})


@business_required
@require_POST
def partner_request(request, pk):
    me = benchmark.ensure_profile(request.business)
    other = get_object_or_404(PartnerProfile, pk=pk)
    if other.pk == me.pk:
        return redirect("matching")
    req, created = PartnershipRequest.objects.get_or_create(
        from_profile=me, to_profile=other, defaults={"message": request.POST.get("message", "")[:300]})
    # Demo partners have no owner to answer. They accept automatically so the flow can be shown end to end.
    if other.is_demo and req.status == "pending":
        req.status = "accepted"
        req.save(update_fields=["status"])
        messages.success(request, f"{other.display_name} so'rovingizni qabul qildi. Kontaktlar ochildi (demo)")
    else:
        messages.success(request, f"So'rov yuborildi. {other.display_name} rozi bo'lsa kontaktlar ochiladi")
    return redirect(safe_next(request, request.POST.get("next"), reverse("matching")))


@business_required
@require_POST
def partner_respond(request, pk):
    me = benchmark.ensure_profile(request.business)
    req = get_object_or_404(PartnershipRequest, pk=pk, to_profile=me)
    req.status = "accepted" if request.POST.get("action") == "accept" else "declined"
    req.save(update_fields=["status"])
    messages.success(request, "Javob saqlandi")
    return redirect("matching")


# ---------------------------------------------------------------- settings

@business_required
def business_settings(request):
    b = request.business
    form = BusinessForm(request.POST or None, instance=b, prefix="b")
    exp_form = ExpenseForm(request.POST or None, prefix="e", initial={"date": analytics.today()})
    if request.method == "POST":
        if "save_business" in request.POST and form.is_valid():
            form.save()
            messages.success(request, "Sozlamalar saqlandi")
            return redirect("settings")
        if "add_expense" in request.POST and exp_form.is_valid():
            e = exp_form.save(commit=False)
            e.business = b
            e.save()
            messages.success(request, "Xarajat qo'shildi")
            return redirect("settings")
    expenses = Expense.objects.filter(business=b)[:12]
    month_start = analytics.today().replace(day=1)
    month_exp = Expense.objects.filter(business=b, date__gte=month_start).aggregate(s=Sum("amount"))["s"] or 0
    return render(request, "core/settings.html", {
        "form": form, "exp_form": exp_form, "expenses": expenses, "month_exp": month_exp,
        "plans": settings.PLANS, "nav": "settings"})


@business_required
@require_POST
def expense_delete(request, pk):
    get_object_or_404(Expense, pk=pk, business=request.business).delete()
    messages.info(request, "Xarajat o'chirildi")
    return redirect("settings")
