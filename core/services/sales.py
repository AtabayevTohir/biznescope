"""Recording and reversing sales with stock updates."""
import uuid
from decimal import Decimal

from django.db import transaction
from django.db.models import F

from core.models import InventoryMovement, Product, Sale, StockoutDay


class StockError(Exception):
    pass


def new_order_ref(prefix="R"):
    return f"{prefix}-{uuid.uuid4().hex[:10].upper()}"


@transaction.atomic
def record_order(business, items, date, source="manual", order_ref=None):
    """items: list of dicts with product (Product), quantity, unit_price (optional), discount_pct (optional).
    Raises StockError if any line exceeds stock. Returns created Sale rows."""
    order_ref = order_ref or new_order_ref("S" if source == "scan" else "R")
    ids = [it["product"].id for it in items]
    locked = {p.id: p for p in Product.objects.select_for_update().filter(business=business, id__in=ids)}
    need = {}
    for it in items:
        need[it["product"].id] = need.get(it["product"].id, 0) + int(it["quantity"])
    for pid, q in need.items():
        p = locked.get(pid)
        if p is None:
            raise StockError("Mahsulot topilmadi")
        if q > p.stock_quantity:
            raise StockError(f"{p.name}: omborda {p.stock_quantity} {p.unit} bor, {q} so'raldi")
    created = []
    for it in items:
        p = locked[it["product"].id]
        q = int(it["quantity"])
        sale = Sale(business=business, product=p, date=date, order_ref=order_ref, quantity=q,
                    unit_price=Decimal(str(it.get("unit_price") or p.selling_price)),
                    unit_cost=p.purchase_cost, discount_pct=Decimal(str(it.get("discount_pct") or 0)),
                    source=source)
        sale.save()
        created.append(sale)
        InventoryMovement.objects.create(business=business, product=p, kind="out", quantity=-q,
                                         note=f"Sotuv {order_ref}", date=date)
    for pid, q in need.items():
        Product.objects.filter(pk=pid).update(stock_quantity=F("stock_quantity") - q)
        p = Product.objects.get(pk=pid)
        if p.stock_quantity == 0:
            StockoutDay.objects.get_or_create(product=p, date=date)
    return created


@transaction.atomic
def delete_sale(sale):
    p = Product.objects.select_for_update().get(pk=sale.product_id)
    if sale.source != "csv":  # imported history did not take stock out, so do not put it back
        Product.objects.filter(pk=p.pk).update(stock_quantity=F("stock_quantity") + sale.quantity)
        InventoryMovement.objects.create(business=sale.business, product=p, kind="return", quantity=sale.quantity,
                                         note=f"Sotuv o'chirildi {sale.order_ref}", date=sale.date)
    sale.delete()


@transaction.atomic
def restock(product, quantity, date, note=""):
    Product.objects.filter(pk=product.pk).update(stock_quantity=F("stock_quantity") + quantity)
    InventoryMovement.objects.create(business=product.business, product=product, kind="in", quantity=quantity,
                                     note=note or "Kirim", date=date)
