"""MoySklad JSON API 1.2 (https://api.moysklad.ru/api/remap/1.2). Token: MoySklad → Настройки → Токены.

Reads: /entity/assortment (products with stock, sale and buy prices) and the sales documents
/entity/retaildemand (retail) and /entity/demand (shipments), positions expanded.
MoySklad money is in minimal units (×100) and it refuses requests without gzip (415).
Limits: 45 requests per 3 s, so pages are fetched one after another with a short pause."""
import time
from datetime import datetime
from decimal import Decimal

from .common import IntegrationError, dec, http_json

BASE = "https://api.moysklad.ru/api/remap/1.2"


def _get(token, path, params=""):
    url = f"{BASE}{path}{'?' + params if params else ''}"
    return http_json("GET", url, {"Authorization": f"Bearer {token}", "Accept": "application/json;charset=utf-8"})


def _id(meta_href):
    return (meta_href or "").rstrip("/").split("/")[-1].split("?")[0]


def _money(v):
    return dec(v) / 100


def check(token):
    data = _get(token, "/context/employee")
    return data.get("name") or data.get("shortFio") or "MoySklad"


def fetch_products(token):
    items, offset = [], 0
    while True:
        data = _get(token, "/entity/assortment", f"limit=1000&offset={offset}")
        rows = data.get("rows") or []
        for r in rows:
            if r.get("meta", {}).get("type") not in ("product", "variant", None):
                continue
            bars = r.get("barcodes") or []
            barcode = next((list(b.values())[0] for b in bars if isinstance(b, dict) and b), "")
            sale = (r.get("salePrices") or [{}])[0].get("value")
            buy = (r.get("buyPrice") or {}).get("value")
            items.append({"ref": r.get("id") or _id(r.get("meta", {}).get("href")), "name": r.get("name", ""),
                          "sku": r.get("article") or r.get("code") or "", "barcode": barcode,
                          "category": (r.get("pathName") or "").split("/")[-1] or "MoySklad",
                          "unit": ((r.get("uom") or {}).get("name") or "dona")[:8],
                          "price": _money(sale), "cost": _money(buy), "stock": r.get("stock", r.get("quantity"))})
        size = (data.get("meta") or {}).get("size", 0)
        offset += 1000
        if not rows or offset >= size:
            break
        time.sleep(0.1)
    return items


def fetch_sales(token, since):
    """Sales lines from retail sales and shipments since `since` (a date)."""
    out = []
    flt = f"moment>={since.isoformat()} 00:00:00"
    for doc in ("retaildemand", "demand"):
        offset = 0
        while True:
            data = _get(token, f"/entity/{doc}", f"limit=100&offset={offset}&expand=positions.assortment"
                                                 f"&filter={_q(flt)}")
            rows = data.get("rows") or []
            for d in rows:
                try:
                    day = datetime.strptime(d["moment"][:10], "%Y-%m-%d").date()
                except (KeyError, ValueError):
                    continue
                positions = (d.get("positions") or {}).get("rows") or []
                for i, pos in enumerate(positions):
                    qty = dec(pos.get("quantity"))
                    price = _money(pos.get("price"))
                    disc = dec(pos.get("discount"))
                    a = pos.get("assortment") or {}
                    ref = a.get("id") or _id((a.get("meta") or {}).get("href"))
                    out.append({"date": day, "ref": ref, "qty": qty,
                                "revenue": qty * price * (Decimal(100) - disc) / 100,
                                "order": f"MS-{(d.get('name') or '')[:20]}-{i}"})
            size = (data.get("meta") or {}).get("size", 0)
            offset += 100
            if not rows or offset >= size:
                break
            time.sleep(0.1)
    return out


def _q(s):
    from urllib.parse import quote
    return quote(s, safe="=<>")


def sync(token, since):
    if not token:
        raise IntegrationError("MoySklad tokeni kiritilmagan")
    return fetch_products(token), fetch_sales(token, since)
