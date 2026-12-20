"""B2B market: find sellers and buyers, rank them with reasons, and run deals between two businesses.

Rules that keep this honest and safe
- Only what a business chose to publish (its listings and its completed-deal count) is visible to others.
  Sales, profit, costs and stock of other shops are never shown or used for ranking.
- Every state change goes through one function here, which checks who is acting and whose turn it is.
  Views and the AI call these functions; nothing else writes Deal.status.
- The AI may search, rank, explain and pre-fill forms. It never publishes a listing, sends or accepts an offer,
  ships, or confirms receipt: those are buttons the owner presses.
- Demo partners (shops created for the demo, no real owner) answer offers automatically so the flow can be shown.
"""
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from core.models import Deal, DealEvent, InventoryMovement, Listing, PartnerProfile, Product
from core.services.analytics import today
from core.services.partner_advice import _key, _same
from core.services.purchasing import _words
from core.services.sales import restock


class MarketError(Exception):
    pass


# ------------------------------------------------------------------ discovery and ranking

def _match(listing_title, words):
    """Share of the product's key words found in the listing title (0..1)."""
    want = _key(words)
    if not want:
        return 0.0
    have = _key(_words(listing_title))
    hit = sum(1 for w in want if any(_same(w, h) for h in have))
    return hit / len(want)


def display_name(business):
    prof = getattr(business, "partner_profile", None)
    return prof.display_name if prof else business.name


def is_demo(business):
    prof = getattr(business, "partner_profile", None)
    return bool(prof and prof.is_demo)


def completed_count(business_ids):
    rows = Deal.objects.filter(status="completed").filter(Q(seller_id__in=business_ids) | Q(buyer_id__in=business_ids))
    out = {}
    for s, b in rows.values_list("seller_id", "buyer_id"):
        out[s] = out.get(s, 0) + 1
        out[b] = out.get(b, 0) + 1
    return out


def _rank(me, listings, words, need_qty, my_cost=None, side="sell"):
    if not listings:
        return []
    ids = {l.business_id for l in listings}
    done = completed_count(ids)
    prices = [float(l.price) for l in listings if l.price > 0]
    best_price = min(prices) if prices else 0
    out = []
    for l in listings:
        match = _match(l.title, words)
        if match <= 0:
            continue
        price = float(l.price)
        if side == "sell":   # we buy: cheaper is better
            price_s = (best_price / price) if price > 0 and best_price else 0.5
        else:                # we sell: a buyer offering more is better
            top = max(prices) if prices else 0
            price_s = (price / top) if top else 0.5
        qty_s = min(1.0, l.quantity / need_qty) if need_qty else 1.0
        same_region = l.business.region == me.region
        delivery_s = (1.0 if same_region else 0.6) / (1 + l.delivery_days / 3)
        n = done.get(l.business_id, 0)
        trust_s = n / (n + 3)
        score = 0.30 * match + 0.25 * price_s + 0.15 * qty_s + 0.15 * delivery_s + 0.15 * trust_s
        reasons = []
        if side == "sell":
            if price > 0 and price == best_price and len(prices) > 1:
                reasons.append("eng arzon narx")
            if my_cost and price > 0 and price < my_cost:
                reasons.append(f"tannarxingizdan {round((1 - price / my_cost) * 100)}% arzon")
            if need_qty and l.quantity >= need_qty:
                reasons.append(f"kerakli {need_qty} {l.unit} bor")
            elif need_qty:
                reasons.append(f"faqat {l.quantity} {l.unit} bor")
        else:
            reasons.append(f"{l.quantity} {l.unit} olmoqchi")
            if price > 0 and price == max(prices) and len(prices) > 1:
                reasons.append("eng yuqori narx")
        reasons.append(("shu hududda, " if same_region else "") + (f"{l.delivery_days} kunda" if l.delivery_days else "shu kuni"))
        reasons.append(f"{n} ta bajarilgan bitim" if n else "platformada yangi")
        out.append({"listing": l, "name": display_name(l.business), "score": round(score * 100), "reasons": reasons,
                    "completed": n, "same_region": same_region})
    out.sort(key=lambda r: -r["score"])
    return out


def _active(kind, me):
    return (Listing.objects.filter(kind=kind, status="active").exclude(business=me)
            .select_related("business", "business__partner_profile"))


def find_sellers(me, product=None, query="", need_qty=None, limit=5):
    """Sell listings from other businesses for this product (or text), best first, each with reasons."""
    words = _words(product.name if product else query)
    my_cost = float(product.purchase_cost) if product and product.purchase_cost else None
    return _rank(me, list(_active("sell", me)), words, need_qty, my_cost, side="sell")[:limit]


def find_buyers(me, product=None, query="", qty=None, limit=5):
    """Buy requests from other businesses for this product, best first, plus a suggested split of `qty`.
    The split is only a suggestion: nobody has bought anything until they accept an offer."""
    words = _words(product.name if product else query)
    ranked = _rank(me, list(_active("buy", me)), words, qty, side="buy")[:limit]
    left = qty or 0
    for r in ranked:
        take = min(left, r["listing"].quantity) if left else 0
        r["suggested_qty"] = take
        left -= take
    return ranked, max(0, left)


def stock_view(business, product, metrics=None):
    """One plain paragraph about a product's stock, the way the owner would say it, plus what the market offers."""
    from core.services.analytics import product_metrics
    m = metrics if metrics is not None else product_metrics(business).get(product.id, {})
    sold30 = m.get("qty_30", 0)
    dl = m.get("days_left")
    lead = business.lead_time_days
    if product.stock_quantity <= 0:
        state, text = "out", f"{product.name} omborda qolmagan."
    elif dl is None:
        state, text = "idle", (f"Omborda {product.stock_quantity} {product.unit} bor, lekin oxirgi 30 kunda sotilmagan.")
    else:
        state = "low" if dl < lead + 7 else ("excess" if dl > 90 else "ok")
        text = (f"Omborda {product.stock_quantity} {product.unit} bor. Oxirgi 30 kunda {sold30} {product.unit} sotilgan. "
                f"Hozirgi sur'atda zaxira taxminan {max(1, round(dl))} kunga yetadi.")
    sellers = buyers = []
    excess_qty = 0
    if state in ("low", "out"):
        sellers = find_sellers(business, product, need_qty=max(1, round((m.get("daily_forecast") or 0) * (lead + business.order_cycle_days))) or None)
    if state in ("excess", "idle"):
        keep = round((m.get("daily_forecast") or 0) * 60)
        excess_qty = max(0, product.stock_quantity - keep)
        buyers, _ = find_buyers(business, product, qty=excess_qty or None)
    cheaper = [s for s in (sellers or find_sellers(business, product, limit=3))
               if product.purchase_cost and 0 < s["listing"].price < product.purchase_cost]
    return {"state": state, "text": text, "sellers": sellers, "buyers": buyers, "excess_qty": excess_qty,
            "cheaper": cheaper, "days_left": dl, "sold30": sold30}


# ------------------------------------------------------------------ deals: one function per transition

def _event(deal, actor, action, text="", terms=False):
    return DealEvent.objects.create(deal=deal, actor=actor, action=action, text=text[:1000],
                                    quantity=deal.quantity if terms else None,
                                    unit_price=deal.unit_price if terms else None,
                                    delivery_days=deal.delivery_days if terms else None)


def _money(v):
    return Decimal(v).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def _check_terms(qty, price, days):
    try:
        qty, price, days = int(qty), _money(price), int(days)
    except Exception:
        raise MarketError("Miqdor, narx va muddatni to'g'ri kiriting")
    if qty < 1 or qty > 1_000_000:
        raise MarketError("Miqdor 1 dan katta bo'lishi kerak")
    if price < 0 or price > Decimal("1000000000"):
        raise MarketError("Narx noto'g'ri")
    if days < 0 or days > 60:
        raise MarketError("Yetkazish muddati 0–60 kun")
    return qty, price, days


def _party(deal, actor):
    if actor.pk not in (deal.buyer_id, deal.seller_id):
        raise MarketError("Bu bitim sizniki emas")


@transaction.atomic
def make_offer(actor, listing, qty, price, days, note="", my_product=None):
    """`my_product`: the actor's own product this trade touches (where bought goods go in, or what is sold)."""
    listing = Listing.objects.select_for_update().get(pk=listing.pk)
    if listing.business_id == actor.pk:
        raise MarketError("O'z e'loningizga taklif yubora olmaysiz")
    if listing.status != "active":
        raise MarketError("E'lon faol emas")
    qty, price, days = _check_terms(qty, price, days)
    if qty > listing.quantity:
        raise MarketError(f"Sotuvchida faqat {listing.quantity} {listing.unit} bor" if listing.kind == "sell"
                          else f"Xaridorga {listing.quantity} {listing.unit} kerak")
    if listing.kind == "sell":
        if qty < listing.min_order:
            raise MarketError(f"Minimal buyurtma {listing.min_order} {listing.unit}")
        buyer, seller = actor, listing.business
        seller_product, buyer_product = listing.product, my_product
    else:
        buyer, seller = listing.business, actor
        buyer_product, seller_product = listing.product, my_product
    if buyer_product and buyer_product.business_id != buyer.pk:
        buyer_product = None
    if seller_product and seller_product.business_id != seller.pk:
        seller_product = None
    if Deal.objects.filter(listing=listing, buyer=buyer, seller=seller, status="offer").exists():
        raise MarketError("Bu e'lon bo'yicha muzokara allaqachon ochiq")
    deal = Deal.objects.create(listing=listing, buyer=buyer, seller=seller, title=listing.title, unit=listing.unit,
                               quantity=qty, unit_price=price, delivery_days=days, terms_by=actor,
                               seller_product=seller_product, buyer_product=buyer_product)
    _event(deal, actor, "offer", note, terms=True)
    _seen(deal, actor)
    transaction.on_commit(lambda: demo_reply(deal.pk))
    return deal


@transaction.atomic
def counter(actor, deal, qty, price, days, text=""):
    deal = Deal.objects.select_for_update().get(pk=deal.pk)
    _party(deal, actor)
    if deal.status != "offer":
        raise MarketError("Muzokara yakunlangan")
    if deal.terms_by_id == actor.pk:
        raise MarketError("Javobni ikkinchi tomon kutmoqda")
    qty, price, days = _check_terms(qty, price, days)
    if deal.listing and qty > deal.listing.quantity:
        raise MarketError(f"E'londa faqat {deal.listing.quantity} {deal.unit}")
    deal.quantity, deal.unit_price, deal.delivery_days, deal.terms_by = qty, price, days, actor
    deal.save()
    _event(deal, actor, "counter", text, terms=True)
    _seen(deal, actor)
    transaction.on_commit(lambda: demo_reply(deal.pk))
    return deal


@transaction.atomic
def accept(actor, deal, text=""):
    deal = Deal.objects.select_for_update().get(pk=deal.pk)
    _party(deal, actor)
    if deal.status != "offer":
        raise MarketError("Muzokara yakunlangan")
    if deal.terms_by_id == actor.pk:
        raise MarketError("O'z taklifingizni qabul qila olmaysiz")
    if deal.listing_id:  # the agreed amount comes off the listing (stock offered, or quantity wanted)
        l = Listing.objects.select_for_update().get(pk=deal.listing_id)
        if deal.quantity > l.quantity:
            raise MarketError(f"E'londa endi faqat {l.quantity} {l.unit} qoldi")
        l.quantity -= deal.quantity
        if l.quantity == 0:
            l.status = "closed"
            l.quantity = 0
        Listing.objects.filter(pk=l.pk).update(quantity=l.quantity, status=l.status)
    deal.status = "accepted"
    deal.save()
    _event(deal, actor, "accept", text)
    _seen(deal, actor)
    transaction.on_commit(lambda: demo_reply(deal.pk))
    return deal


@transaction.atomic
def reject(actor, deal, text=""):
    deal = Deal.objects.select_for_update().get(pk=deal.pk)
    _party(deal, actor)
    if deal.status != "offer" or deal.terms_by_id == actor.pk:
        raise MarketError("Hozir rad etib bo'lmaydi")
    deal.status = "rejected"
    deal.save()
    _event(deal, actor, "reject", text)
    _seen(deal, actor)
    return deal


@transaction.atomic
def cancel(actor, deal, text=""):
    """Withdraw your own open offer, or call off an agreed deal before it ships (stock goes back to the listing)."""
    deal = Deal.objects.select_for_update().get(pk=deal.pk)
    _party(deal, actor)
    if deal.status == "offer" and deal.terms_by_id != actor.pk:
        raise MarketError("Taklifni rad eting yoki qarshi taklif yuboring")
    if deal.status not in ("offer", "accepted"):
        raise MarketError("Jo'natilgan bitimni bekor qilib bo'lmaydi")
    if deal.status == "accepted" and deal.listing_id:
        l = Listing.objects.select_for_update().get(pk=deal.listing_id)
        Listing.objects.filter(pk=l.pk).update(quantity=l.quantity + deal.quantity, status="active")
    deal.status = "cancelled"
    deal.save()
    _event(deal, actor, "cancel", text)
    _seen(deal, actor)
    return deal


@transaction.atomic
def ship(actor, deal, text=""):
    deal = Deal.objects.select_for_update().get(pk=deal.pk)
    if actor.pk != deal.seller_id:
        raise MarketError("Faqat sotuvchi jo'natadi")
    if deal.status != "accepted":
        raise MarketError("Avval kelishish kerak")
    if deal.seller_product_id:
        p = Product.objects.select_for_update().get(pk=deal.seller_product_id)
        if p.stock_quantity < deal.quantity:
            raise MarketError(f"Omboringizda {p.name} yetarli emas: {p.stock_quantity} {p.unit}")
        Product.objects.filter(pk=p.pk).update(stock_quantity=p.stock_quantity - deal.quantity)
        InventoryMovement.objects.create(business=deal.seller, product=p, kind="out", quantity=-deal.quantity,
                                         note=f"Bozor: {deal.number}", date=today())
    deal.status = "shipped"
    deal.save()
    _event(deal, actor, "ship", text)
    _seen(deal, actor)
    transaction.on_commit(lambda: demo_reply(deal.pk))
    return deal


@transaction.atomic
def receive(actor, deal, product=None, text=""):
    """Buyer confirms the goods arrived: the deal is complete and, if chosen, stock is added to the buyer's product."""
    deal = Deal.objects.select_for_update().get(pk=deal.pk)
    if actor.pk != deal.buyer_id:
        raise MarketError("Faqat xaridor qabul qiladi")
    if deal.status != "shipped":
        raise MarketError("Hali jo'natilmagan")
    product = product or deal.buyer_product
    if product and product.business_id == actor.pk:
        restock(product, deal.quantity, today(), note=f"Bozor: {deal.number}")
        deal.buyer_product = product
    deal.status = "completed"
    deal.save()
    _event(deal, actor, "receive", text)
    _seen(deal, actor)
    return deal


def message(actor, deal, text):
    _party(deal, actor)
    text = (text or "").strip()
    if not text:
        raise MarketError("Xabar bo'sh")
    if deal.events.filter(actor=actor, action="message", created_at__gte=timezone.now() - timedelta(minutes=1)).count() >= 10:
        raise MarketError("Juda tez. Bir daqiqadan keyin yozing")
    e = _event(deal, actor, "message", text)
    Deal.objects.filter(pk=deal.pk).update(updated_at=timezone.now())
    _seen(deal, actor)
    return e


def _seen(deal, business):
    field = "buyer_seen_at" if business.pk == deal.buyer_id else "seller_seen_at"
    Deal.objects.filter(pk=deal.pk).update(**{field: timezone.now()})


mark_seen = _seen


# ------------------------------------------------------------------ what needs my attention

def needs_action(business):
    """Deals waiting for this business: answer an offer, ship, confirm receipt, or unread messages (2 queries)."""
    from django.db.models import F
    q = (Q(status="offer") & ~Q(terms_by=business)) | Q(status="accepted", seller=business) | Q(status="shipped", buyer=business)
    mine = Deal.objects.filter(Q(buyer=business) | Q(seller=business))
    ids = set(mine.filter(q).values_list("id", flat=True))
    unread = (DealEvent.objects.filter(deal__in=mine.filter(status__in=Deal.OPEN)).exclude(actor=business)
              .filter(Q(deal__buyer=business, deal__buyer_seen_at__isnull=True)
                      | Q(deal__buyer=business, created_at__gt=F("deal__buyer_seen_at"))
                      | Q(deal__seller=business, deal__seller_seen_at__isnull=True)
                      | Q(deal__seller=business, created_at__gt=F("deal__seller_seen_at")))
              .values_list("deal_id", flat=True).distinct())
    ids.update(unread)
    return ids


def my_turn(deal, business):
    if deal.status == "offer":
        return deal.terms_by_id != business.pk
    if deal.status == "accepted":
        return deal.seller_id == business.pk
    if deal.status == "shipped":
        return deal.buyer_id == business.pk
    return False


# ------------------------------------------------------------------ demo partners answer by themselves

def demo_reply(deal_id):
    deal = Deal.objects.select_related("buyer__partner_profile", "seller__partner_profile", "listing").get(pk=deal_id)
    if deal.status in ("completed", "rejected", "cancelled"):
        return
    demo_side = None
    for side in (deal.seller, deal.buyer):
        if is_demo(side) and not (deal.status == "offer" and deal.terms_by_id == side.pk):
            demo_side = side
    if not demo_side:
        return
    ref = deal.listing.price if deal.listing and deal.listing.price else deal.unit_price
    try:
        if deal.status == "offer":
            if demo_side.pk == deal.seller_id:      # demo sells: wants at least ~97% of its price
                ratio = float(deal.unit_price / ref) if ref else 1
                if ratio >= 0.97:
                    accept(demo_side, deal, "Kelishdik. Ertaga jo'natamiz")
                elif ratio >= 0.85 and deal.events.filter(actor=demo_side, action="counter").count() < 2:
                    mid = _money((deal.unit_price + ref) / 2 / 500) * 500
                    counter(demo_side, deal, deal.quantity, mid, deal.delivery_days,
                            "Bu narxda qiyin. O'rtasida kelishaylik")
                else:
                    reject(demo_side, deal, "Afsus, bu narxga bera olmaymiz")
            else:                                   # demo buys: pays at most ~3% over its target
                ratio = float(deal.unit_price / ref) if ref else 1
                if ratio <= 1.03:
                    accept(demo_side, deal, "Rozimiz. Jo'natishingizni kutamiz")
                elif ratio <= 1.2 and deal.events.filter(actor=demo_side, action="counter").count() < 2:
                    mid = _money((deal.unit_price + ref) / 2 / 500) * 500
                    counter(demo_side, deal, deal.quantity, mid, deal.delivery_days, "Biroz arzonroq bo'lsa olamiz")
                else:
                    reject(demo_side, deal, "Bizning byudjetimizdan yuqori")
        elif deal.status == "accepted" and demo_side.pk == deal.seller_id:
            ship(demo_side, deal, "Jo'natildi. Qabul qilganingizni tasdiqlang")
        elif deal.status == "shipped" and demo_side.pk == deal.buyer_id:
            receive(demo_side, deal, text="Oldik, rahmat")
    except MarketError:
        pass


# ------------------------------------------------------------------ short page hints (products page, dashboard)

def page_hints(business, metrics, limit=3):
    """At most `limit` one-line hints, most urgent first: running out (with the best offer), cheaper elsewhere,
    piling up (with buyers). Each hint has text, a link and a button label."""
    from django.urls import reverse
    lead = business.lead_time_days
    sellers_cache = {}
    low, cheap, slow = [], [], []
    for p in business.products.filter(is_active=True):
        m = metrics.get(p.id, {})
        dl = m.get("days_left")
        if p.stock_quantity <= 0 or (dl is not None and dl < lead + 7):
            rows = sellers_cache.setdefault(p.id, find_sellers(business, p, limit=3))
            if rows:
                r = rows[0]
                low.append((dl or 0, {"tone": "low", "icon": "alert-triangle",
                    "text": f"{p.name} {'tugagan' if p.stock_quantity <= 0 else str(max(1, round(dl))) + ' kunda tugaydi'}. "
                            f"Bozorda {len(rows)} ta taklif, eng mosi {r['name']} — "
                            + f"{int(r['listing'].price):,}".replace(",", " ") + " so'm",
                    "link": reverse("market") + "?tab=sell&q=" + p.name, "cta": "Takliflar"}))
        elif (dl is None or dl > 90) and p.stock_quantity * p.purchase_cost >= 100_000:
            buyers, _ = find_buyers(business, p, limit=3)
            keep = round((m.get("daily_forecast") or 0) * 60)
            extra = max(0, p.stock_quantity - keep)
            text = (f"{p.name}: ~{extra} {p.unit} ortiqcha. " +
                    (f"{len(buyers)} ta biznes sotib olmoqchi" if buyers else "Sotuvga chiqarsangiz, xaridorlar topadi"))
            slow.append((-float(p.stock_quantity * p.purchase_cost), {"tone": "slow", "icon": "package-open", "text": text,
                         "link": reverse("listing_create") + f"?product={p.pk}&qty={extra}", "cta": "Sotuvga chiqarish"}))
        if p.purchase_cost:
            rows = sellers_cache.get(p.id) or find_sellers(business, p, limit=3)
            for r in rows:
                if 0 < r["listing"].price < p.purchase_cost * Decimal("0.95"):
                    pct = round((1 - float(r["listing"].price / p.purchase_cost)) * 100)
                    cheap.append((-pct, {"tone": "cheap", "icon": "badge-percent",
                        "text": f"{r['name']} {p.name.lower()}ni tannarxingizdan {pct}% arzon sotmoqda",
                        "link": reverse("listing_detail", args=[r["listing"].pk]), "cta": "Ko'rish"}))
                    break
    # the most urgent shortages first, but always leave room for one other kind of hint if there is one
    low = [h for _, h in sorted(low, key=lambda x: x[0])]
    rest = [h for _, h in sorted(cheap, key=lambda x: x[0])][:1] + [h for _, h in sorted(slow, key=lambda x: x[0])]
    take_low = limit - min(len(rest), max(1, limit // 2))
    out = low[:take_low]
    return (out + rest)[:limit]
