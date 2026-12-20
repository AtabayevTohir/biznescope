"""Read a photo of a handwritten sales notebook (daftar) into sales rows.

The image is sent to the vision model once, never stored. The owner reviews every row before anything
is saved, and can change the matched product, quantity, price and date.
"""
import difflib
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import F

from core.ai import provider as ai
from core.models import Product, Sale, StockoutDay
from core.services.analytics import today
from core.services.sales import new_order_ref

MAX_BYTES = 4 * 1024 * 1024
MAX_ROWS = 60

SCHEMA = {
    "type": "object",
    "properties": {
        "page_date": {"type": "string", "description": "Date written on the page as YYYY-MM-DD, empty if none"},
        "entries": {"type": "array", "items": {"type": "object", "properties": {
            "item": {"type": "string", "description": "Product as written"},
            "quantity": {"type": "number"},
            "unit_price": {"type": "number", "description": "Price per unit in so'm, 0 if not written"},
            "line_total": {"type": "number", "description": "Line total in so'm, 0 if not written"},
            "date": {"type": "string", "description": "YYYY-MM-DD if the line has its own date, else empty"},
        }, "required": ["item", "quantity"]}},
        "unreadable_lines": {"type": "integer"},
    },
    "required": ["entries"],
}

PROMPT = """This is a photo of a small Uzbek shop's handwritten sales notebook (daftar). It may be in Uzbek (Latin or Cyrillic) or Russian.
Extract every sales line: the product as written, quantity, unit price and line total in so'm.
Common shorthand: "ta"/"dona"/"шт" = pieces; "ming"/"k"/"т" = thousand (25 ming = 25000); a dash or "x" may separate quantity and price.
If only a line total is written, give it as line_total and leave unit_price 0. Never invent lines; count lines you cannot read in unreadable_lines.
The shop's products, for spelling reference only: {catalog}"""


class NotebookError(Exception):
    pass


def sniff_mime(head):
    if head[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"msf1", b"heif"):
        return "image/heic"
    return None


def _num(v):
    try:
        return Decimal(str(v)).quantize(Decimal("1"))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(0)


def _date(v, fallback):
    try:
        d = date.fromisoformat(str(v)[:10])
        if today() - timedelta(days=400) <= d <= today():
            return d
    except ValueError:
        pass
    return fallback


def match_product(products, text):
    """Return (product, confidence 0-100) for a handwritten item name."""
    t = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if not t:
        return None, 0
    best, best_score = None, 0.0
    for p in products:
        name = p.name.lower()
        score = difflib.SequenceMatcher(None, t, name).ratio()
        words = [w for w in re.split(r"\W+", t) if len(w) >= 3]
        if words and any(w[:4] in name for w in words):
            score = max(score, 0.55 + 0.1 * sum(1 for w in words if w[:4] in name))
        if t in (p.sku.lower(), p.barcode):
            score = 1.0
        if score > best_score:
            best, best_score = p, score
    return (best, round(min(best_score, 1.0) * 100)) if best_score >= 0.45 else (None, round(best_score * 100))


def extract(business, data):
    if len(data) > MAX_BYTES:
        raise NotebookError("Rasm 4 MB dan katta. Kichikroq rasm yuboring")
    mime = sniff_mime(data[:16])
    if not mime:
        raise NotebookError("Faqat JPG, PNG, WEBP yoki HEIC rasm qabul qilinadi")
    products = list(business.products.filter(is_active=True))
    catalog = "; ".join(p.name for p in products[:80])
    try:
        result = ai.get_provider().extract_json(PROMPT.format(catalog=catalog), data, mime, SCHEMA)
    except ai.AINotConfigured:
        raise NotebookError("AI kaliti ulanmagan. Vercel sozlamalarida ANTHROPIC_API_KEY yoki GEMINI_API_KEY qo'shilishi kerak")
    except ai.AIError as e:
        raise NotebookError(str(e))
    page_date = _date(result.get("page_date"), today())
    rows = []
    for e in (result.get("entries") or [])[:MAX_ROWS]:
        qty = int(_num(e.get("quantity")))
        if qty <= 0:
            continue
        p, conf = match_product(products, e.get("item"))
        price = _num(e.get("unit_price"))
        total = _num(e.get("line_total"))
        if price <= 0 and total > 0:
            price = (total / qty).quantize(Decimal("1"))
        if price <= 0 and p:
            price = p.selling_price
        rows.append({"item": str(e.get("item", ""))[:120], "quantity": qty, "unit_price": str(price),
                     "date": _date(e.get("date"), page_date).isoformat(),
                     "product_id": p.id if p else None, "confidence": conf})
    return {"rows": rows, "unreadable": int(result.get("unreadable_lines") or 0), "page_date": page_date.isoformat()}


@transaction.atomic
def save(business, rows, reduce_stock=True):
    """rows: dicts with product_id, quantity, unit_price, date (already validated by the view)."""
    products = {p.id: p for p in Product.objects.select_for_update().filter(
        business=business, id__in=[r["product_id"] for r in rows])}
    ref = new_order_ref("D")
    created = 0
    for r in rows:
        p = products.get(r["product_id"])
        if not p:
            continue
        s = Sale(business=business, product=p, date=r["date"], order_ref=ref, quantity=r["quantity"],
                 unit_price=r["unit_price"], unit_cost=p.purchase_cost, discount_pct=0, source="photo")
        s.save()
        created += 1
        if reduce_stock:
            new = max(0, p.stock_quantity - r["quantity"])
            Product.objects.filter(pk=p.pk).update(stock_quantity=new)
            p.stock_quantity = new
            if new == 0:
                StockoutDay.objects.get_or_create(product=p, date=r["date"])
    return created, ref
