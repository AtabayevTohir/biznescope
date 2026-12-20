"""Views for the assistant, notebook-photo import and purchase orders."""
import json
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from core.ai import agent, notebook
from core.ai import provider as ai
from core.models import ChatMessage, PartnerProfile, PurchaseOrder, PurchaseOrderLine
from core.services import benchmark, forecasting, purchasing
from core.services.analytics import today
from core.views import business_required

SESSION_KEY = "notebook_draft"


def _msg_json(m):
    provider = m.provider or ""
    return {"id": m.id, "role": m.role, "content": m.content, "cards": m.cards or [],
            "offline": provider.startswith("offline"),
            "note": provider.split(":", 1)[1] if provider.startswith("offline:") else "",
            "time": m.created_at.isoformat()}


# ------------------------------------------------------------------ assistant

@business_required
def assistant(request):
    b = request.business
    history = list(ChatMessage.objects.filter(business=b).order_by("-created_at", "-id")[:30])[::-1]
    return render(request, "core/assistant.html", {
        "history": [_msg_json(m) for m in history], "suggestions": agent.SUGGESTIONS,
        "product_count": b.products.filter(is_active=True).count(), "sale_count": b.sales.count(),
        "last_sale": b.sales.order_by("-date").values_list("date", flat=True).first(),
        "ai_ready": ai.is_configured(), "prefill": request.GET.get("q", "")[:300], "nav": "assistant"})


@business_required
@require_POST
def assistant_api(request):
    b = request.business
    try:
        payload = json.loads(request.body or "{}")
    except ValueError:
        return JsonResponse({"detail": "Noto'g'ri so'rov"}, status=400)
    text = str(payload.get("message", "")).strip()
    intent = payload.get("intent")
    intent = intent if intent in {s["id"] for s in agent.SUGGESTIONS} | {"draft"} else None
    if not text:
        return JsonResponse({"detail": "Savol bo'sh"}, status=400)
    if len(text) > agent.MAX_INPUT:
        return JsonResponse({"detail": f"Savol {agent.MAX_INPUT} belgidan oshmasin"}, status=400)
    if agent.over_limit(b):
        return JsonResponse({"detail": "Soatlik limit tugadi. Birozdan keyin urinib ko'ring"}, status=429)
    msg = agent.ask(b, text, intent)
    return JsonResponse(_msg_json(msg))


@business_required
@require_POST
def assistant_clear(request):
    ChatMessage.objects.filter(business=request.business).delete()
    return redirect("assistant")


# ------------------------------------------------------------------ notebook photo

@business_required
def notebook_upload(request):
    b = request.business
    draft = request.session.get(SESSION_KEY)
    if request.method == "POST" and request.FILES.get("photo"):
        f = request.FILES["photo"]
        if f.size > notebook.MAX_BYTES:
            messages.error(request, "Rasm 4 MB dan katta")
            return redirect("notebook")
        try:
            draft = notebook.extract(b, f.read())
        except notebook.NotebookError as e:
            messages.error(request, str(e))
            return redirect("notebook")
        if not draft["rows"]:
            messages.error(request, "Rasmda savdo qatorlari topilmadi. Yorug'roq va to'g'ri burchakdan suratga oling")
            return redirect("notebook")
        request.session[SESSION_KEY] = draft
        return redirect("notebook")
    products = b.products.filter(is_active=True).order_by("name")
    rows = []
    if draft:
        by_id = {p.id: p for p in products}
        for i, r in enumerate(draft["rows"]):
            p = by_id.get(r["product_id"])
            rows.append({**r, "i": i, "product": p,
                         "total": int(Decimal(r["unit_price"]) * r["quantity"]) if r["unit_price"] else 0})
    return render(request, "core/notebook.html", {
        "draft": draft, "rows": rows, "products": products, "ai_ready": ai.is_configured(), "nav": "notebook"})


@business_required
@require_POST
def notebook_confirm(request):
    b = request.business
    draft = request.session.get(SESSION_KEY)
    if not draft:
        return redirect("notebook")
    valid_ids = set(b.products.filter(is_active=True).values_list("id", flat=True))
    rows, errors = [], 0
    for i in range(len(draft["rows"])):
        if request.POST.get(f"use_{i}") != "on":
            continue
        try:
            pid = int(request.POST.get(f"product_{i}", "0"))
            qty = int(request.POST.get(f"qty_{i}", "0"))
            price = Decimal(request.POST.get(f"price_{i}", "0").replace(" ", ""))
            d = date.fromisoformat(request.POST.get(f"date_{i}", ""))
        except (ValueError, InvalidOperation):
            errors += 1
            continue
        if pid not in valid_ids or not (0 < qty <= 100000) or not (0 <= price <= 10 ** 10) or d > today():
            errors += 1
            continue
        rows.append({"product_id": pid, "quantity": qty, "unit_price": price, "date": d})
    if not rows:
        messages.error(request, "Saqlash uchun qator tanlanmadi" + (f" ({errors} ta qator xato)" if errors else ""))
        return redirect("notebook")
    created, ref = notebook.save(b, rows, reduce_stock=request.POST.get("reduce_stock") == "on")
    request.session.pop(SESSION_KEY, None)
    forecasting.run_forecasts(b)
    messages.success(request, f"{created} ta savdo daftardan saqlandi (chek {ref})" + (f", {errors} ta qator o'tkazildi" if errors else ""))
    return redirect(reverse("sales") + "?source=photo")


@business_required
@require_POST
def notebook_discard(request):
    request.session.pop(SESSION_KEY, None)
    return redirect("notebook")


# ------------------------------------------------------------------ purchase orders

@business_required
def po_list(request):
    orders = PurchaseOrder.objects.filter(business=request.business).select_related("supplier").prefetch_related("lines")
    return render(request, "core/po_list.html", {"orders": orders, "nav": "po"})


@business_required
@require_POST
def po_create(request):
    try:
        po = purchasing.draft(request.business)
    except purchasing.POError as e:
        messages.error(request, str(e))
        return redirect("recommendations")
    messages.success(request, f"{po.number} qoralamasi yaratildi. Tekshirib tasdiqlang")
    return redirect("po_detail", pk=po.pk)


@business_required
def po_detail(request, pk):
    b = request.business
    po = get_object_or_404(PurchaseOrder.objects.select_related("supplier"), pk=pk, business=b)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "save" and po.status == "draft":
                for line in po.lines.all():
                    raw = request.POST.get(f"qty_{line.pk}", "")
                    if raw.strip() == "0":
                        line.delete()
                        continue
                    try:
                        q = int(raw)
                    except ValueError:
                        continue
                    if 0 < q <= 1_000_000:
                        line.quantity = q
                        line.save(update_fields=["quantity"])
                sid = request.POST.get("supplier")
                po.supplier = PartnerProfile.objects.filter(pk=sid).first() if sid and sid.isdigit() else None
                po.note = request.POST.get("note", "")[:300]
                po.save(update_fields=["supplier", "note", "updated_at"])
                messages.success(request, "Qoralama saqlandi")
            elif action == "approve":
                purchasing.approve(po)
                messages.success(request, f"{po.number} tasdiqlandi. Endi yetkazib beruvchiga yuborishingiz mumkin")
            elif action == "sent":
                purchasing.mark_sent(po)
                messages.success(request, "Yuborilgan deb belgilandi")
            elif action == "receive":
                purchasing.receive(po)
                messages.success(request, f"Mol qabul qilindi, qoldiq {po.total_units} birlikka oshdi")
            elif action == "cancel":
                purchasing.cancel(po)
                messages.info(request, "Buyurtma bekor qilindi")
        except purchasing.POError as e:
            messages.error(request, str(e))
        return redirect("po_detail", pk=po.pk)

    me = benchmark.ensure_profile(b)
    candidates = purchasing.supplier_candidates(po)
    supplier_connected = bool(po.supplier and purchasing.connected(me, po.supplier))
    text = purchasing.message_text(po)
    return render(request, "core/po_detail.html", {
        "po": po, "lines": po.lines.select_related("product"), "candidates": candidates,
        "supplier_connected": supplier_connected, "message": text,
        "telegram_url": "https://t.me/share/url?url=" + quote(" ") + "&text=" + quote(text), "nav": "po"})
