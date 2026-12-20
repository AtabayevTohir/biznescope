"""Bozor: B2B listings, offers and deals between businesses, all inside the app (no phone numbers needed)."""
from django.contrib import messages
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .forms import ListingForm, OfferForm
from .models import Business, Deal, Listing, Product
from .services import analytics, market
from .views import business_required


def _hints(b, limit=4):
    """Contextual AI hints for the market page: what is running out (and who sells it), what is piling up (and who buys it)."""
    pm = analytics.product_metrics(b)
    lead = b.lead_time_days
    low, slow = [], []
    for p in b.products.filter(is_active=True):
        m = pm.get(p.id, {})
        dl = m.get("days_left")
        if p.stock_quantity <= 0 or (dl is not None and dl < lead + 7):
            low.append((dl if dl is not None else 0, p, m))
        elif (dl is None or dl > 90) and p.stock_quantity * p.purchase_cost >= 100_000:
            slow.append((-float(p.stock_quantity * p.purchase_cost), p, m))
    out = []
    half = max(1, limit // 2)
    for _, p, m in sorted(low, key=lambda x: x[0])[:limit - min(half, len(slow))]:
        need = max(1, round((m.get("daily_forecast") or 0) * (lead + b.order_cycle_days)))
        sellers = market.find_sellers(b, p, need_qty=need, limit=3)
        if sellers:
            out.append({"kind": "low", "p": p, "m": m, "need": need, "rows": sellers})
    for _, p, m in sorted(slow, key=lambda x: x[0])[:limit - len(out)]:
        keep = round((m.get("daily_forecast") or 0) * 60)
        extra = max(0, p.stock_quantity - keep)
        buyers, left = market.find_buyers(b, p, qty=extra or None, limit=3)
        out.append({"kind": "slow", "p": p, "m": m, "extra": extra, "rows": buyers, "left": left})
    return out[:limit]


@business_required
def market_home(request):
    b = request.business
    tab = request.GET.get("tab", "sell")
    tab = tab if tab in ("sell", "buy") else "sell"
    q = request.GET.get("q", "").strip()[:80]
    region = request.GET.get("region", "")
    if q:
        rows = (market.find_sellers(b, query=q, limit=40) if tab == "sell" else market.find_buyers(b, query=q, limit=40)[0])
        if region:
            rows = [r for r in rows if r["listing"].business.region == region]
    else:
        qs = (Listing.objects.filter(kind=tab, status="active").exclude(business=b)
              .select_related("business", "business__partner_profile"))
        if region:
            qs = qs.filter(business__region=region)
        listings = list(qs[:200])
        # own trade and own region first, then newest
        listings.sort(key=lambda l: (l.business.business_type != b.business_type, l.business.region != b.region))
        listings = listings[:60]
        done = market.completed_count({l.business_id for l in listings})
        rows = [{"listing": l, "name": market.display_name(l.business), "score": None, "reasons": [],
                 "completed": done.get(l.business_id, 0), "same_region": l.business.region == b.region} for l in listings]
    return render(request, "core/market.html", {
        "tab": tab, "q": q, "region": region, "rows": rows, "regions": Business.REGION_CHOICES,
        "hints": _hints(b) if not q else [], "action_count": len(market.needs_action(b)),
        "mine_count": b.listings.filter(status="active").count(), "nav": "market"})


@business_required
def market_mine(request):
    b = request.business
    if request.method == "POST":
        l = get_object_or_404(Listing, pk=request.POST.get("id"), business=b)
        action = request.POST.get("action")
        if action in ("active", "paused", "closed"):
            if action == "active" and l.quantity <= 0:
                messages.error(request, "Miqdor 0. Avval miqdorni yangilang")
            else:
                l.status = action
                l.save(update_fields=["status", "updated_at"])
                messages.success(request, f"E'lon: {l.get_status_display().lower()}")
        return redirect("market_mine")
    listings = b.listings.select_related("product").order_by("status", "-created_at")
    return render(request, "core/market_mine.html", {"listings": listings, "nav": "market",
                                                     "action_count": len(market.needs_action(b))})


@business_required
def listing_form(request, pk=None):
    b = request.business
    obj = get_object_or_404(Listing, pk=pk, business=b) if pk else None
    if request.method == "POST":
        form = ListingForm(request.POST, instance=obj, business=b)
        if form.is_valid():
            l = form.save(commit=False)
            l.business = b
            if l.product and not l.category:
                l.category = l.product.category
            l.save()
            messages.success(request, "E'lon saqlandi va bozorda ko'rinadi" if not obj else "E'lon yangilandi")
            return redirect("listing_detail", pk=l.pk)
    else:
        initial = {}
        pid = request.GET.get("product")
        if not obj and pid and pid.isdigit():
            p = b.products.filter(pk=pid).first()
            if p:
                kind = request.GET.get("kind", "sell")
                qty = request.GET.get("qty", "")
                initial = {"kind": kind if kind in ("sell", "buy") else "sell", "product": p, "title": p.name,
                           "unit": p.unit, "quantity": int(qty) if qty.isdigit() and int(qty) > 0 else None,
                           "price": p.purchase_cost, "min_order": 1, "delivery_days": 1}
        form = ListingForm(instance=obj, initial=initial, business=b)
    return render(request, "core/listing_form.html", {"form": form, "obj": obj, "nav": "market"})


@business_required
def listing_detail(request, pk):
    b = request.business
    l = get_object_or_404(Listing.objects.select_related("business", "business__partner_profile", "product"), pk=pk)
    own = l.business_id == b.pk
    if not own and l.status != "active":
        messages.error(request, "Bu e'lon endi faol emas")
        return redirect("market")
    form = None
    if not own:
        if request.method == "POST":
            form = OfferForm(request.POST, business=b)
            if form.is_valid():
                c = form.cleaned_data
                try:
                    d = market.make_offer(b, l, c["quantity"], c["unit_price"], c["delivery_days"], c["note"], c["my_product"])
                except market.MarketError as e:
                    form.add_error(None, str(e))
                else:
                    messages.success(request, "Taklif yuborildi")
                    return redirect("deal_room", pk=d.pk)
        else:
            mine = b.products.filter(is_active=True)
            guess = next((p for p in mine if market._match(l.title, market._words(p.name)) > 0), None)
            form = OfferForm(initial={"quantity": l.min_order if l.kind == "sell" else min(l.quantity, guess.stock_quantity if guess else l.quantity),
                                      "unit_price": int(l.price), "delivery_days": l.delivery_days, "my_product": guess},
                             business=b)
    done = market.completed_count({l.business_id}).get(l.business_id, 0)
    deals = l.deals.select_related("buyer", "seller").order_by("-updated_at") if own else \
        l.deals.filter(Q(buyer=b) | Q(seller=b)).order_by("-updated_at")
    return render(request, "core/listing_detail.html", {
        "l": l, "own": own, "form": form, "seller_name": market.display_name(l.business), "completed": done,
        "deals": deals, "same_region": l.business.region == b.region, "nav": "market"})


@business_required
def deals(request):
    b = request.business
    show = request.GET.get("show", "open")
    qs = Deal.objects.filter(Q(buyer=b) | Q(seller=b)).select_related("buyer", "seller", "buyer__partner_profile",
                                                                       "seller__partner_profile")
    qs = qs.filter(status__in=Deal.OPEN) if show == "open" else qs.exclude(status__in=Deal.OPEN)
    attention = market.needs_action(b)
    rows = [{"d": d, "other": market.display_name(d.other(b)), "role": d.role(b), "turn": market.my_turn(d, b),
             "new": d.id in attention} for d in qs[:100]]
    return render(request, "core/deals.html", {"rows": rows, "show": show, "nav": "market",
                                               "action_count": len(attention)})


@business_required
def deal_room(request, pk):
    b = request.business
    d = get_object_or_404(Deal.objects.select_related("buyer", "seller", "listing", "buyer_product", "seller_product",
                                                      "buyer__partner_profile", "seller__partner_profile"),
                          Q(buyer=b) | Q(seller=b), pk=pk)
    if request.method == "POST":
        action = request.POST.get("action")
        text = request.POST.get("text", "")[:1000]
        try:
            if action == "message":
                market.message(b, d, text)
            elif action == "accept":
                market.accept(b, d, text)
                messages.success(request, "Kelishildi")
            elif action == "reject":
                market.reject(b, d, text)
            elif action == "cancel":
                market.cancel(b, d, text)
            elif action == "counter":
                form = OfferForm(request.POST, business=b)
                form.fields["my_product"].required = False
                if not form.is_valid():
                    raise market.MarketError("Miqdor, narx va muddatni to'g'ri kiriting")
                c = form.cleaned_data
                market.counter(b, d, c["quantity"], c["unit_price"], c["delivery_days"], text)
                messages.success(request, "Qarshi taklif yuborildi")
            elif action == "ship":
                market.ship(b, d, text)
                messages.success(request, "Jo'natildi deb belgilandi")
            elif action == "receive":
                pid = request.POST.get("product")
                p = b.products.filter(pk=pid).first() if pid and pid.isdigit() else None
                market.receive(b, d, p, text)
                messages.success(request, "Bitim yakunlandi" + (f". {p.name} omborga qo'shildi" if p else ""))
        except market.MarketError as e:
            messages.error(request, str(e))
        return redirect(reverse("deal_room", args=[d.pk]) + "#end")
    market.mark_seen(d, b)
    role = d.role(b)
    other = d.other(b)
    events = list(d.events.select_related("actor"))
    steps = [("offer", "Muzokara"), ("accepted", "Kelishildi"), ("shipped", "Jo'natildi"), ("completed", "Yakunlandi")]
    order = [s for s, _ in steps]
    cur = order.index(d.status) if d.status in order else -1
    return render(request, "core/deal_room.html", {
        "d": d, "role": role, "other_name": market.display_name(other), "other": other, "events": events,
        "turn": market.my_turn(d, b), "steps": steps, "cur": cur,
        "my_products": b.products.filter(is_active=True).order_by("name"),
        "default_product": d.buyer_product if role == "buyer" else d.seller_product,
        "completed": market.completed_count({other.pk}).get(other.pk, 0), "nav": "market"})
