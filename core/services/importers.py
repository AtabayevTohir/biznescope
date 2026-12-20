"""CSV import. Detects three formats from the header row:

1. BIZNESCOPE   date, sku, quantity, unit_price[, discount_pct, unit_cost, order_ref, product_name, category, barcode]
2. Kaggle "Store Item Demand Forecasting Challenge"   date, store, item, sales
3. Kaggle "Online Retail II" (UCI)   Invoice, StockCode, Description, Quantity, InvoiceDate, Price, Customer ID, Country
   (also the older "Online Retail" headers InvoiceNo / UnitPrice)

Imported rows are history: they do not reduce current stock unless asked.
"""
import io
import random
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation



class _LazyPandas:
    """pandas is the slowest import on a serverless cold start; load it on first use only."""
    def __getattr__(self, name):
        import pandas
        globals()["pd"] = pandas
        return getattr(pandas, name)


pd = _LazyPandas()
from django.db import transaction
from django.db.models import F

from core.models import Product, Sale

BATCH = 2000


@dataclass
class ImportResult:
    fmt: str = ""
    rows_read: int = 0
    imported: int = 0
    skipped: int = 0
    products_created: int = 0
    errors: list = field(default_factory=list)
    date_from: object = None
    date_to: object = None
    shift_days: int = 0


def _norm(cols):
    return {c.strip().lower().replace(" ", "_"): c for c in cols}


def detect(columns):
    c = set(_norm(columns))
    if {"date", "store", "item", "sales"} <= c:
        return "kaggle_store_item"
    if ({"invoice", "stockcode", "quantity", "invoicedate", "price"} <= c or
            {"invoiceno", "stockcode", "quantity", "invoicedate", "unitprice"} <= c):
        return "kaggle_online_retail"
    if {"date", "sku", "quantity"} <= c:
        return "biznescope"
    return None


def read_csv(file_obj):
    raw = file_obj.read()
    if isinstance(raw, bytes):
        for enc in ("utf-8-sig", "cp1251", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
    else:
        text = raw
    sample = text[:2048]
    sep = ";" if sample.count(";") > sample.count(",") else ","
    df = pd.read_csv(io.StringIO(text), sep=sep)
    df.columns = [c.strip() for c in df.columns]
    return df


def _dec(v, default=None):
    try:
        if pd.isna(v):
            return default
        return Decimal(str(v).replace(" ", "").replace(",", "."))
    except (InvalidOperation, ValueError):
        return default


def _shift_days(series):
    """Days to add so the newest row lands on yesterday. Multiple of 7 keeps weekdays intact."""
    from datetime import timedelta
    from core.services.analytics import today
    last = pd.to_datetime(series, errors="coerce").max()
    if pd.isna(last):
        return 0
    gap = ((today() - timedelta(days=1)) - last.date()).days
    return (gap // 7) * 7 if gap > 0 else 0


def import_file(business, file_obj, reduce_stock=False, store_filter=1, price_scale=None, max_rows=None,
                shift_to_today=True):
    df = read_csv(file_obj)
    fmt = detect(df.columns)
    res = ImportResult(fmt=fmt or "unknown", rows_read=len(df))
    if fmt is None:
        res.errors.append("Ustunlar tanilmadi. Kerakli ustunlar: date, sku, quantity, unit_price "
                          "(yoki Kaggle formatlari)")
        return res
    if max_rows:
        df = df.head(max_rows)
    cols = _norm(df.columns)
    shift = 0
    if shift_to_today and fmt != "biznescope":
        shift = _shift_days(df[cols["date"] if fmt == "kaggle_store_item" else cols["invoicedate"]])
    res.shift_days = shift
    if fmt == "biznescope":
        _import_biznescope(business, df, res, reduce_stock)
    elif fmt == "kaggle_store_item":
        _import_store_item(business, df, res, store_filter, shift)
    else:
        _import_online_retail(business, df, res, price_scale, shift)
    return res


def _flush(objs, res):
    for o in objs:
        o.compute_totals()
    Sale.objects.bulk_create(objs, batch_size=BATCH)
    res.imported += len(objs)
    objs.clear()


@transaction.atomic
def _import_biznescope(business, df, res, reduce_stock):
    cols = _norm(df.columns)
    g = lambda row, k, d=None: row.get(cols[k], d) if k in cols else d
    products = {p.sku: p for p in business.products.all()}
    objs, used = [], {}
    for i, row in enumerate(df.to_dict("records"), start=2):
        sku = str(g(row, "sku", "")).strip()
        date = pd.to_datetime(g(row, "date"), errors="coerce", dayfirst=False)
        qty = _dec(g(row, "quantity"))
        if not sku or pd.isna(date) or qty is None or qty <= 0:
            res.skipped += 1
            if len(res.errors) < 10:
                res.errors.append(f"{i}-qator: sana, SKU yoki miqdor noto'g'ri")
            continue
        p = products.get(sku)
        price = _dec(g(row, "unit_price"))
        if p is None:
            name = g(row, "product_name") or sku
            if price is None:
                res.skipped += 1
                if len(res.errors) < 10:
                    res.errors.append(f"{i}-qator: '{sku}' mahsuloti yo'q va narx berilmagan")
                continue
            cost = _dec(g(row, "unit_cost"), price * Decimal("0.65"))
            p = Product.objects.create(business=business, sku=sku, name=str(name)[:160],
                                       category=str(g(row, "category") or "Import")[:80],
                                       barcode=str(g(row, "barcode") or "")[:64],
                                       selling_price=price, purchase_cost=cost, stock_quantity=0)
            products[sku] = p
            res.products_created += 1
        objs.append(Sale(business=business, product=p, date=date.date(), quantity=int(qty),
                         unit_price=price or p.selling_price,
                         unit_cost=_dec(g(row, "unit_cost"), p.purchase_cost),
                         discount_pct=_dec(g(row, "discount_pct"), Decimal(0)),
                         order_ref=str(g(row, "order_ref") or f"CSV-{date.date()}-{i}")[:40], source="csv"))
        used[p.id] = used.get(p.id, 0) + int(qty)
        _track_dates(res, date.date())
        if len(objs) >= BATCH:
            _flush(objs, res)
    _flush(objs, res)
    if reduce_stock:
        for pid, q in used.items():
            p = Product.objects.get(pk=pid)
            Product.objects.filter(pk=pid).update(stock_quantity=max(0, p.stock_quantity - q))


def _track_dates(res, d):
    res.date_from = d if res.date_from is None or d < res.date_from else res.date_from
    res.date_to = d if res.date_to is None or d > res.date_to else res.date_to


# Kaggle store-item has 50 anonymous items. We give them grocery names and plausible UZS prices so the
# demo reads naturally; the sales volumes are the real Kaggle numbers.
STORE_ITEM_NAMES = [
    "Non", "Sut 1 l", "Qatiq", "Tuxum 10 dona", "Shakar 1 kg", "Un 2 kg", "Guruch 1 kg", "Yog' 1 l", "Choy qora",
    "Choy ko'k", "Makaron", "Tuz", "Pishloq", "Kolbasa", "Suv 1.5 l", "Gazli ichimlik", "Sharbat 1 l", "Pechenye",
    "Shokolad", "Konfet 1 kg", "Muzqaymoq", "Kofe", "Sovun", "Shampun", "Tish pastasi", "Kir yuvish kukuni",
    "Idish yuvish vositasi", "Qog'oz sochiq", "Tagliklar", "Mayonez", "Ketchup", "Tomat pastasi", "Konserva baliq",
    "Go'sht konservasi", "No'xat", "Loviya", "Grechka", "Sariyog'", "Smetana", "Tvorog", "Kefir", "Yogurt",
    "Asal", "Murabbo", "Yong'oq", "Mayiz", "Kartoshka chipsi", "Semechka", "Batareya", "Gugurt",
]


@transaction.atomic
def _import_store_item(business, df, res, store_filter, shift=0):
    cols = _norm(df.columns)
    df = df[df[cols["store"]] == int(store_filter)] if store_filter else df
    rng = random.Random(42)
    products = {p.sku: p for p in business.products.all()}
    objs = []
    for row in df.itertuples(index=False):
        rowd = row._asdict()
        item = int(rowd[cols["item"]])
        qty = int(rowd[cols["sales"]])
        date = pd.to_datetime(rowd[cols["date"]], errors="coerce") + pd.Timedelta(days=shift)
        if pd.isna(date) or qty <= 0:
            res.skipped += 1
            continue
        sku = f"KG-ITEM-{item:02d}"
        p = products.get(sku)
        if p is None:
            price = Decimal(rng.choice(range(4000, 60000, 500)))
            p = Product.objects.create(
                business=business, sku=sku, name=STORE_ITEM_NAMES[(item - 1) % len(STORE_ITEM_NAMES)],
                category="Kaggle import", selling_price=price,
                purchase_cost=(price * Decimal(rng.uniform(0.6, 0.8))).quantize(Decimal("1")),
                stock_quantity=qty * 14, min_stock=qty * 3, unit="dona")
            products[sku] = p
            res.products_created += 1
        objs.append(Sale(business=business, product=p, date=date.date(), quantity=qty, unit_price=p.selling_price,
                         unit_cost=p.purchase_cost, order_ref=f"KG-{date.date()}-{item}", source="csv"))
        _track_dates(res, date.date())
        if len(objs) >= BATCH:
            _flush(objs, res)
    _flush(objs, res)


@transaction.atomic
def _import_online_retail(business, df, res, price_scale, shift=0):
    cols = _norm(df.columns)
    inv = cols.get("invoice") or cols.get("invoiceno")
    price_col = cols.get("price") or cols.get("unitprice")
    scale = Decimal(str(price_scale or 15000))  # GBP -> UZS-like scale so numbers look local
    df = df.dropna(subset=[cols["stockcode"], cols["quantity"], price_col])
    df = df[(df[cols["quantity"]] > 0) & (df[price_col] > 0)]
    df = df[~df[inv].astype(str).str.startswith("C")]  # cancelled invoices
    res.skipped = res.rows_read - len(df)
    # Keep the 60 best-selling stock codes so the catalogue stays manageable
    top = df.groupby(cols["stockcode"])[cols["quantity"]].sum().nlargest(60).index
    df = df[df[cols["stockcode"]].isin(top)]
    products = {p.sku: p for p in business.products.all()}
    objs = []
    for row in df.to_dict("records"):
        sku = str(row[cols["stockcode"]])[:64]
        date = pd.to_datetime(row[cols["invoicedate"]], errors="coerce") + pd.Timedelta(days=shift)
        if pd.isna(date):
            continue
        p = products.get(sku)
        price = (Decimal(str(row[price_col])) * scale).quantize(Decimal("100"))
        if p is None:
            p = Product.objects.create(
                business=business, sku=sku, name=str(row.get(cols.get("description", ""), sku) or sku).title()[:160],
                category="Online Retail", selling_price=price,
                purchase_cost=(price * Decimal("0.6")).quantize(Decimal("100")), stock_quantity=0)
            products[sku] = p
            res.products_created += 1
        objs.append(Sale(business=business, product=p, date=date.date(), quantity=int(row[cols["quantity"]]),
                         unit_price=price, unit_cost=p.purchase_cost,
                         order_ref=f"OR-{row[inv]}"[:40], source="csv"))
        _track_dates(res, date.date())
        if len(objs) >= BATCH:
            _flush(objs, res)
    _flush(objs, res)


TEMPLATE_CSV = (
    "date,sku,quantity,unit_price,discount_pct,unit_cost,order_ref,product_name,category,barcode\n"
    "2026-12-01,SH-TS-M-001,2,89000,0,42000,R-1001,Erkaklar futbolkasi,Erkaklar,4780001000017\n"
    "2026-12-01,SH-JN-M-002,1,249000,10,135000,R-1001,Erkaklar jinsi shimi,Erkaklar,4780001000024\n"
)
