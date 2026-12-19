"""JSON endpoints (Django REST Framework). All data is scoped to the signed-in owner's business."""
from rest_framework import permissions, serializers, status, viewsets
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from .models import Product
from .services import analytics, forecasting
from .services.sales import StockError, record_order


def _business(request):
    return getattr(request.user, "business", None)


class ProductSerializer(serializers.ModelSerializer):
    def validate_sku(self, value):
        b = _business(self.context["request"])
        qs = Product.objects.filter(business=b, sku__iexact=value.strip())
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("Bu SKU allaqachon mavjud")
        return value.strip()

    def validate(self, data):
        price = data.get("selling_price", getattr(self.instance, "selling_price", None))
        cost = data.get("purchase_cost", getattr(self.instance, "purchase_cost", None))
        if price is not None and cost is not None and cost > price:
            raise serializers.ValidationError({"purchase_cost": "Tannarx sotish narxidan yuqori"})
        return data

    class Meta:
        model = Product
        fields = ["id", "name", "sku", "barcode", "category", "size", "color", "unit", "selling_price",
                  "purchase_cost", "stock_quantity", "min_stock"]


class ProductViewSet(viewsets.ModelViewSet):
    serializer_class = ProductSerializer

    def get_queryset(self):
        b = _business(self.request)
        return b.products.filter(is_active=True) if b else Product.objects.none()

    def perform_create(self, serializer):
        serializer.save(business=_business(self.request))


@api_view(["GET"])
def dashboard_series(request):
    b = _business(request)
    return Response(analytics.revenue_series(b, request.GET.get("period", "30d")))


@api_view(["GET"])
def forecast_chart(request):
    return Response(forecasting.business_outlook(_business(request))["chart"])


@api_view(["GET"])
def product_forecast(request, pk):
    b = _business(request)
    p = b.products.filter(pk=pk).first()
    if not p:
        return Response({"detail": "Topilmadi"}, status=404)
    f = forecasting.forecast_product(p)
    return Response({
        "product": {"id": p.id, "name": p.name, "unit": p.unit, "stock": p.stock_quantity},
        "method": f["method"], "method_label": forecasting.METHOD_LABELS[f["method"]],
        "qty": round(f["qty"], 1), "low": round(f["low"], 1), "high": round(f["high"], 1),
        "mae": f["mae"] and round(f["mae"], 3), "wmape": None if f["wmape"] is None else round(f["wmape"], 3), "confidence": f["confidence"], "compared": f["compared"],
        "labels": forecasting.METHOD_LABELS, "note": f["note"], "history_days": f["history_days"],
        "chart": forecasting.product_chart(p, f)})


@api_view(["GET"])
def lookup(request):
    b = _business(request)
    code = (request.GET.get("code") or "").strip()
    if not code:
        return Response({"found": False})
    p = b.products.filter(is_active=True, barcode=code).first() or b.products.filter(is_active=True, sku__iexact=code).first()
    if not p:
        return Response({"found": False, "code": code})
    return Response({"found": True, "product": ProductSerializer(p).data})


@api_view(["GET"])
def search(request):
    b = _business(request)
    q = (request.GET.get("q") or "").strip()
    qs = b.products.filter(is_active=True)
    if q:
        qs = qs.filter(name__icontains=q) | qs.filter(sku__icontains=q)
    return Response(ProductSerializer(qs.order_by("name")[:8], many=True).data)


class OrderLine(serializers.Serializer):
    product_id = serializers.IntegerField()
    quantity = serializers.IntegerField(min_value=1, max_value=100000)
    discount_pct = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=0, max_value=100, required=False)


class OrderIn(serializers.Serializer):
    items = OrderLine(many=True, allow_empty=False)
    date = serializers.DateField(required=False)


@api_view(["POST"])
def create_order(request):
    b = _business(request)
    ser = OrderIn(data=request.data)
    ser.is_valid(raise_exception=True)
    products = {p.id: p for p in b.products.filter(id__in=[i["product_id"] for i in ser.validated_data["items"]])}
    items = []
    for line in ser.validated_data["items"]:
        p = products.get(line["product_id"])
        if not p:
            return Response({"detail": "Mahsulot topilmadi"}, status=400)
        items.append({"product": p, "quantity": line["quantity"], "discount_pct": line.get("discount_pct") or 0})
    try:
        sales = record_order(b, items, ser.validated_data.get("date") or analytics.today(), source="scan")
    except StockError as e:
        return Response({"detail": str(e)}, status=400)
    total = sum(s.total_revenue for s in sales)
    return Response({"ok": True, "order_ref": sales[0].order_ref, "total": str(total), "lines": len(sales)},
                    status=status.HTTP_201_CREATED)
