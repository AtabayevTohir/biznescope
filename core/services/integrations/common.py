import base64
import gzip
import hashlib
import json
import logging
import time
import urllib.error
import urllib.request
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction

from core.models import Product, Sale
from core.services.analytics import today

log = logging.getLogger(__name__)
TIMEOUT = 60
SYNC_DAYS = 180          # history pulled on each sync
MAX_PRODUCTS = 20_000
MAX_SALE_ROWS = 300_000


class IntegrationError(Exception):
    """Shown to the owner as is, so the message is plain Uzbek and never contains the token."""


# ------------------------------------------------------------------ token storage

def _fernet():
    from cryptography.fernet import Fernet
    key = base64.urlsafe_b64encode(hashlib.sha256(("integrations:" + settings.SECRET_KEY).encode()).digest())
    return Fernet(key)


def encrypt(token):
    return _fernet().encrypt(token.encode()).decode()


def decrypt(blob):
    from cryptography.fernet import InvalidToken
    try:
        return _fernet().decrypt(blob.encode()).decode()
    except (InvalidToken, ValueError):
        raise IntegrationError("Saqlangan kalitni o'qib bo'lmadi. Kalitni qaytadan kiriting")


def hint(token):
    return ("…" + token[-4:]) if len(token) > 4 else "…"


# ------------------------------------------------------------------ HTTP

def http_json(method, url, headers=None, body=None, timeout=TIMEOUT, retries=2):
    """JSON request with gzip support and a short retry on rate limits / server errors."""
    data = json.dumps(body).encode() if body is not None else None
    h = {"Accept": "application/json", "Accept-Encoding": "gzip", "User-Agent": "BIZNESCOPE/1.0"}
    if data is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip" or raw[:2] == b"\x1f\x8b":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            if e.code in (401, 403):
                raise IntegrationError("Kalit noto'g'ri yoki ruxsat yetarli emas (tizim kirishni rad etdi)")
            if e.code == 404:
                raise IntegrationError("Manzil topilmadi (404). Tizim API'si o'zgargan bo'lishi mumkin")
            if e.code == 429:
                raise IntegrationError("Tizim so'rovlar limitiga yetdi. Bir daqiqadan keyin qayta urinib ko'ring")
            log.warning("integration HTTP %s %s", e.code, url.split("?")[0])
            raise IntegrationError(f"Tizim xato qaytardi ({e.code})")
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise IntegrationError("Tizimga ulanib bo'lmadi. Internet yoki tizim manzilini tekshiring")
        except (ValueError, OSError):
            raise IntegrationError("Tizim javobini o'qib bo'lmadi")


def http_bytes(url, timeout=TIMEOUT):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "BIZNESCOPE/1.0"}), timeout=timeout) as r:
            return r.read()
    except Exception:
        raise IntegrationError("Hisobot faylini yuklab bo'lmadi")


def dec(v, default=Decimal(0)):
    if v is None or v == "":
        return default
    try:
        return Decimal(str(v).replace(" ", "").replace("\u00a0", "").replace(",", "."))
    except (InvalidOperation, ValueError):
        return default


# ------------------------------------------------------------------ landing data in BIZNESCOPE

def upsert_products(business, items, source):
    """items: dicts with ref, name, sku, barcode, category, unit, price, cost, stock (any may be missing except ref/name).
    Match order: external ref → barcode → SKU → create. Stock and prices come from the connected system (it is the truth).
    Returns {ref: Product}."""
    if len(items) > MAX_PRODUCTS:
        raise IntegrationError(f"Mahsulot juda ko'p ({len(items)}). Hozircha {MAX_PRODUCTS} tagacha")
    existing = list(business.products.all())
    by_ref = {p.external_ref: p for p in existing if p.external_ref}
    by_bar = {p.barcode: p for p in existing if p.barcode}
    by_sku = {p.sku.lower(): p for p in existing}
    out, created, updated = {}, 0, 0
    with transaction.atomic():
        for it in items:
            ref = f"{source}:{it['ref']}"
            bar = (it.get("barcode") or "").strip()[:64]
            sku = (it.get("sku") or "").strip()[:64]
            p = by_ref.get(ref) or (by_bar.get(bar) if bar else None) or (by_sku.get(sku.lower()) if sku else None)
            price, cost = dec(it.get("price")), dec(it.get("cost"))
            stock = it.get("stock")
            if p is None:
                if not sku or sku.lower() in by_sku:
                    sku = f"{source[:2].upper()}-{hashlib.md5(ref.encode()).hexdigest()[:8].upper()}"
                p = Product(business=business, name=(it.get("name") or sku)[:160], sku=sku, barcode=bar,
                            category=(it.get("category") or "Import")[:80], unit=(it.get("unit") or "dona")[:8],
                            selling_price=price, purchase_cost=cost if cost > 0 else price * Decimal("0.7"),
                            stock_quantity=max(0, int(dec(stock))) if stock is not None else 0, external_ref=ref)
                p.save()
                created += 1
                by_sku[sku.lower()] = p
            else:
                p.external_ref = ref
                if price > 0:
                    p.selling_price = price
                if cost > 0:
                    p.purchase_cost = cost
                if stock is not None:
                    p.stock_quantity = max(0, int(dec(stock)))
                if bar and not p.barcode:
                    p.barcode = bar
                p.save(update_fields=["external_ref", "selling_price", "purchase_cost", "stock_quantity", "barcode", "updated_at"])
                updated += 1
            out[it["ref"]] = p
            if bar:
                by_bar[bar] = p
    return out, created, updated


def replace_sales(business, rows, source, since, products_by_ref):
    """rows: dicts with date, ref (or sku/barcode), qty, revenue, cost(optional), order(optional).
    Earlier synced sales from this source since `since` are replaced, so a re-sync never doubles numbers."""
    if len(rows) > MAX_SALE_ROWS:
        raise IntegrationError("Savdo qatorlari juda ko'p. Davrni qisqartiring")
    by_bar = {p.barcode: p for p in business.products.exclude(barcode="")}
    by_sku = {p.sku.lower(): p for p in business.products.all()}
    objs, skipped = [], 0
    for i, r in enumerate(rows):
        p = products_by_ref.get(r.get("ref")) if r.get("ref") else None
        if p is None and r.get("barcode"):
            p = by_bar.get(str(r["barcode"]).strip())
        if p is None and r.get("sku"):
            p = by_sku.get(str(r["sku"]).strip().lower())
        qty = dec(r.get("qty"))
        if p is None or qty <= 0 or not r.get("date"):
            skipped += 1
            continue
        q = max(1, int(qty.to_integral_value()))   # weighed goods (kg) are rounded; the money total stays exact
        revenue = dec(r.get("revenue"))
        unit_price = (revenue / q) if revenue > 0 else p.selling_price
        cost = dec(r.get("cost"))
        unit_cost = (cost / q) if cost > 0 else p.purchase_cost
        objs.append(Sale(business=business, product=p, date=r["date"], quantity=q,
                         unit_price=unit_price.quantize(Decimal("0.01")), unit_cost=unit_cost.quantize(Decimal("0.01")),
                         discount_pct=Decimal(0), order_ref=str(r.get("order") or f"{source}-{i}")[:40], source=source))
    for o in objs:
        o.compute_totals()
    with transaction.atomic():
        deleted, _ = Sale.objects.filter(business=business, source=source, date__gte=since).delete()
        Sale.objects.bulk_create(objs, batch_size=2000)
    return len(objs), skipped


def after_sync(business):
    """Numbers changed: forecasts and recommendations are rebuilt from the new history."""
    from core.models import Forecast
    from core.services import recommendations
    Forecast.objects.filter(business=business).delete()
    try:
        recommendations.generate(business)
    except Exception:
        log.exception("recommendations after sync failed")


def since_date(days=SYNC_DAYS):
    return today() - timedelta(days=days)
