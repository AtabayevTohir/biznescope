"""Purchase orders: drafted by the owner or the assistant, approved only by the owner, received into stock."""
import math
import re
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from core.models import PartnerProfile, PurchaseOrder, PurchaseOrderLine, Recommendation
from core.services import benchmark
from core.services.analytics import today
from core.services.sales import restock


class POError(Exception):
    pass


def _words(text):
    return {w for w in re.split(r"[^a-zа-яo'ʻ’]+", (text or "").lower().replace("‘", "'")) if len(w) >= 3}


def supplier_candidates(po):
    """Partners whose offers overlap with the products in this order, best first."""
    me = benchmark.ensure_profile(po.business)
    words = set()
    for line in po.lines.select_related("product"):
        words |= _words(line.product.name) | _words(line.product.category)
    out = []
    for p in PartnerProfile.objects.exclude(pk=me.pk):
        offers = PartnerProfile.tags(p.offers)
        if not offers:
            continue
        hits = {o for o in offers if _words(o) & words}
        if not hits:
            continue
        score, *_ = benchmark.match_score(me, p)
        out.append({"profile": p, "hits": sorted(hits), "score": round(score * 100),
                    "connected": connected(me, p)})
    out.sort(key=lambda r: (-len(r["hits"]), -r["score"]))
    return out


def connected(me, other):
    from core.models import PartnershipRequest
    return PartnershipRequest.objects.filter(status="accepted").filter(
        from_profile__in=[me, other], to_profile__in=[me, other]).exists()


@transaction.atomic
def draft(business, items=None, supplier=None, by_agent=False, note=""):
    """items: list of (product, quantity, reason). Without items, uses open reorder recommendations."""
    if items is None:
        items = []
        for r in Recommendation.objects.filter(business=business, kind="reorder", is_done=False).select_related("product"):
            q = int(r.metrics.get("order_qty") or 0)
            if r.product and q > 0:
                rng = r.metrics.get("range") or [q, q]
                items.append((r.product, q, f"Prognoz: {rng[0]}–{rng[1]} {r.product.unit}"))
    items = [(p, int(q), reason) for p, q, reason in items if p and p.business_id == business.id and int(q) > 0]
    if not items:
        raise POError("Buyurtma uchun mahsulot yo'q")
    po = PurchaseOrder.objects.create(business=business, supplier=supplier, created_by_agent=by_agent,
                                      note=note[:300])
    for p, q, reason in items:
        PurchaseOrderLine.objects.create(order=po, product=p, quantity=min(q, 1_000_000),
                                         unit_cost=p.purchase_cost, reason=(reason or "")[:200])
    if supplier is None:
        cands = supplier_candidates(po)
        if cands:
            po.supplier = cands[0]["profile"]
            po.save(update_fields=["supplier"])
    return po


def approve(po):
    if po.status != "draft":
        raise POError("Faqat qoralamani tasdiqlash mumkin")
    if not po.lines.exists():
        raise POError("Buyurtma bo'sh")
    po.status, po.approved_at = "approved", timezone.now()
    po.save(update_fields=["status", "approved_at", "updated_at"])


def mark_sent(po):
    if po.status != "approved":
        raise POError("Avval buyurtmani tasdiqlang")
    po.status, po.sent_at = "sent", timezone.now()
    po.save(update_fields=["status", "sent_at", "updated_at"])


@transaction.atomic
def receive(po):
    if po.status not in ("approved", "sent"):
        raise POError("Faqat tasdiqlangan yoki yuborilgan buyurtma qabul qilinadi")
    for line in po.lines.select_related("product"):
        restock(line.product, line.quantity, today(), note=f"{po.number} bo'yicha kirim")
    po.status, po.received_at = "received", timezone.now()
    po.save(update_fields=["status", "received_at", "updated_at"])


def cancel(po):
    if po.status in ("received", "cancelled"):
        raise POError("Bu buyurtmani bekor qilib bo'lmaydi")
    po.status = "cancelled"
    po.save(update_fields=["status", "updated_at"])


def message_text(po):
    b = po.business
    lines = [f"Assalomu alaykum! {b.name} ({b.city or b.get_region_display()}) dan buyurtma {po.number}:", ""]
    for i, l in enumerate(po.lines.select_related("product"), 1):
        extra = " ".join(x for x in [l.product.size, l.product.color] if x)
        lines.append(f"{i}. {l.product.name}{' (' + extra + ')' if extra else ''} — {l.quantity} {l.product.unit}")
    lines += ["", f"Jami: {po.total_units} birlik. Narx va yetkazib berish muddatini tasdiqlab bera olasizmi?"]
    if b.phone:
        lines.append(f"Aloqa: {b.phone}")
    return "\n".join(lines)
