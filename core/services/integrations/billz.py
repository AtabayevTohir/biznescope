"""BILLZ 2.0 Public API (https://api-admin.billz.ai, docs: docs.billz.io).

Auth: the shop's integration key (BILLZ → Sozlamalar → Integratsiyalar) is exchanged for an access token
at POST /v1/auth/login. Catalog, stock and prices: GET /v2/products (paged, limit ≤ 300).
Sales by product and day: POST /v1/report-export/product-general (JSON file, gzip, link valid 1 hour).
Purchase price is returned as 0 when the key's role may not see cost; then our own cost is kept.
Limit: about 2 requests per second."""
import gzip
import json
import time
from datetime import datetime

from .common import IntegrationError, dec, http_bytes, http_json

BASE = "https://api-admin.billz.ai"
PLATFORM_ID = "7d4a4c38-dd84-4902-b744-0488b80a4c01"   # static value BILLZ documents for integrations


def _headers(token):
    return {"Authorization": f"Bearer {token}", "platform-id": PLATFORM_ID, "accept-language": "ru"}


def login(secret):
    data = http_json("POST", f"{BASE}/v1/auth/login", body={"secret_token": secret})
    token = ((data or {}).get("data") or {}).get("access_token")
    if not token:
        raise IntegrationError("BILLZ kalitni qabul qilmadi. Integratsiya kalitini tekshiring")
    return token


def _list(data, *keys):
    """BILLZ wraps lists differently per method; find the first list we recognise."""
    if isinstance(data, list):
        return data
    for k in keys:
        v = data.get(k) if isinstance(data, dict) else None
        if isinstance(v, list):
            return v
        if isinstance(v, dict):
            inner = _list(v, *keys)
            if inner:
                return inner
    return []


def shops(token):
    data = http_json("GET", f"{BASE}/v1/shop?page=1&limit=100&only_allowed=true", _headers(token))
    return [{"id": s.get("id"), "name": s.get("name", "")} for s in _list(data, "shops", "data", "items") if s.get("id")]


def fetch_products(token, shop_ids):
    items, page = [], 1
    while True:
        data = http_json("GET", f"{BASE}/v2/products?limit=200&page={page}", _headers(token))
        rows = _list(data, "products", "data", "items")
        for r in rows:
            stocks = r.get("shop_measurement_values") or []
            prices = r.get("shop_prices") or []
            mine = lambda xs: [x for x in xs if not shop_ids or x.get("shop_id") in shop_ids]
            stock = sum(dec(x.get("active_measurement_value", x.get("total_measurement_value"))) for x in mine(stocks))
            pr = (mine(prices) or prices or [{}])[0]
            cats = r.get("categories") or []
            unit = (r.get("measurement_unit") or {})
            items.append({"ref": r.get("id"), "name": r.get("name", ""), "sku": r.get("sku") or "",
                          "barcode": r.get("barcode") or "",
                          "category": (cats[0].get("name") if cats and isinstance(cats[0], dict) else "") or "BILLZ",
                          "unit": (unit.get("short_name") or unit.get("name") or "dona")[:8],
                          "price": dec(pr.get("retail_price")), "cost": dec(pr.get("supply_price")), "stock": stock})
        count = (data.get("count") if isinstance(data, dict) else None) or 0
        if not rows or page * 200 >= count or page >= 200:
            break
        page += 1
        time.sleep(0.6)
    return items


def fetch_sales(token, shop_ids, since, until):
    body = {"shop_ids": shop_ids, "start_date": since.isoformat(), "end_date": until.isoformat(), "currency": "UZS",
            "detalization": "day",
            "fields": ["date", "product_sku", "product_barcode", "product_name", "net_sold_measurement_value",
                       "net_sales", "sold_supply_sum"]}
    data = http_json("POST", f"{BASE}/v1/report-export/product-general?format=json&compress=true",
                     {**_headers(token), "Billz-Response-Channel": "HTTP"}, body, timeout=620)
    url = ((data or {}).get("data") or {}).get("url")
    if not url:
        err = ((data or {}).get("error") or {}).get("message")
        raise IntegrationError("BILLZ savdo hisobotini bermadi" + (f": {err[:120]}" if err else ""))
    raw = http_bytes(url, timeout=120)
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    report = json.loads(raw.decode("utf-8"))
    rows = report.get("rows") or []
    if report.get("rows_count") is not None and report["rows_count"] != len(rows):
        raise IntegrationError("BILLZ hisoboti to'liq kelmadi. Qayta sinxronlang")
    out = []
    for r in rows:
        try:
            day = datetime.strptime(str(r.get("date"))[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        out.append({"date": day, "sku": r.get("product_sku"), "barcode": r.get("product_barcode"),
                    "qty": dec(r.get("net_sold_measurement_value")), "revenue": dec(r.get("net_sales")),
                    "cost": dec(r.get("sold_supply_sum"))})
    return out


def sync(secret, since, until, shop_ids=None):
    if not secret:
        raise IntegrationError("BILLZ integratsiya kaliti kiritilmagan")
    token = login(secret)
    ids = shop_ids or [s["id"] for s in shops(token)]
    return fetch_products(token, ids), fetch_sales(token, ids, since, until)
