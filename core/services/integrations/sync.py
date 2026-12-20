"""One entry point per kind of sync. Views call these; each returns a short result dict for the page."""
from django.utils import timezone

from core.models import Integration

from . import billz, moysklad, onec
from .common import IntegrationError, after_sync, decrypt, encrypt, hint, replace_sales, since_date, upsert_products
from core.services.analytics import today


def connect(business, provider, token):
    """Check the key with the system first; save it (encrypted) only if it works."""
    token = (token or "").strip()
    if len(token) < 8 or len(token) > 2000:
        raise IntegrationError("Kalit juda qisqa yoki noto'g'ri")
    if provider == "moysklad":
        who = moysklad.check(token)
    elif provider == "billz":
        t = billz.login(token)
        who = ", ".join(s["name"] for s in billz.shops(t)[:3]) or "BILLZ"
    else:
        raise IntegrationError("Bu tizim kalit bilan ulanmaydi")
    integ, _ = Integration.objects.update_or_create(
        business=business, provider=provider,
        defaults={"token_enc": encrypt(token), "token_hint": hint(token), "status": "connected", "last_error": "",
                  "options": {"account": who[:120]}})
    return integ


def disconnect(business, provider):
    Integration.objects.filter(business=business, provider=provider).update(token_enc="", token_hint="", status="off")


def run(integ, days=None):
    """Pull products, stock and sales from a connected system and rebuild forecasts."""
    b = integ.business
    since = since_date(days) if days else since_date()
    try:
        token = decrypt(integ.token_enc) if integ.token_enc else ""
        if integ.provider == "moysklad":
            products, sales = moysklad.sync(token, since)
        elif integ.provider == "billz":
            products, sales = billz.sync(token, since, today(), integ.options.get("shop_ids"))
        else:
            raise IntegrationError("1C fayl orqali yuklanadi")
        result = land(b, integ.provider, products, sales, since)
    except IntegrationError as e:
        integ.status, integ.last_error = "error", str(e)[:300]
        integ.save(update_fields=["status", "last_error", "updated_at"])
        raise
    integ.status, integ.last_error, integ.last_result, integ.last_sync_at = "connected", "", result, timezone.now()
    integ.save(update_fields=["status", "last_error", "last_result", "last_sync_at", "updated_at"])
    return result


def land(business, source, products, sales, since):
    by_ref, created, updated = upsert_products(business, products, source)
    imported, skipped = replace_sales(business, sales, source, since, by_ref) if sales is not None else (0, 0)
    after_sync(business)
    return {"products": len(products), "created": created, "updated": updated, "sales": imported, "skipped": skipped,
            "since": since.isoformat()}


def onec_upload(business, import_xml=None, offers_xml=None, sales_file=None):
    """1C: catalog files and/or a sales report. Products named in the report but missing in the catalog are added."""
    products, sales, skipped_rows = [], None, 0
    if import_xml or offers_xml:
        products = onec.parse_commerceml(import_xml, offers_xml)
    since = since_date()
    if sales_file:
        rows, skipped_rows = onec.parse_sales_table(sales_file[0], sales_file[1])
        since = min(r["date"] for r in rows)
        known = {p.name.strip().lower() for p in business.products.all()} | {(i.get("name") or "").lower() for i in products}
        for r in rows:
            nm = r["name"]
            if nm and nm.lower() not in known and not r["sku"] and not r["barcode"]:
                products.append({"ref": "name:" + nm.lower()[:100], "name": nm,
                                 "price": (r["revenue"] / r["qty"]) if r["revenue"] else 0, "stock": None})
                known.add(nm.lower())
        # rows matched by name map to the product created/updated above
        for r in rows:
            if r["name"] and not r["sku"] and not r["barcode"]:
                r["ref"] = "name:" + r["name"].lower()[:100]
        sales = rows
    if not products and sales is None:
        raise IntegrationError("Hech qanday fayl tanlanmadi")
    by_ref, created, updated = upsert_products(business, products, "onec")
    # sales rows matched by name: products that already existed under the same name
    if sales is not None:
        by_name = {p.name.strip().lower(): p for p in business.products.all()}
        for r in sales:
            if r.get("ref", "").startswith("name:") and r["ref"] not in by_ref:
                p = by_name.get(r["name"].lower())
                if p:
                    by_ref[r["ref"]] = p
        imported, skipped = replace_sales(business, sales, "onec", since, by_ref)
    else:
        imported, skipped = 0, 0
    after_sync(business)
    result = {"products": len(products), "created": created, "updated": updated, "sales": imported,
              "skipped": skipped + skipped_rows, "since": since.isoformat()}
    Integration.objects.update_or_create(business=business, provider="onec",
                                         defaults={"status": "connected", "last_error": "", "last_result": result,
                                                   "last_sync_at": timezone.now()})
    return result
