"""Ulanishlar: MoySklad and BILLZ by key, 1C by exchange files. Keys are checked before saving and never shown again."""
from django.contrib import messages
from django.shortcuts import redirect, render

from .models import Integration
from .services.integrations import sync
from .services.integrations.common import IntegrationError
from .views import business_required

MAX_UPLOAD = 25 * 1024 * 1024


@business_required
def integrations(request):
    b = request.business
    if request.method == "POST":
        action = request.POST.get("action", "")
        provider = request.POST.get("provider", "")
        try:
            if action == "connect" and provider in ("moysklad", "billz"):
                integ = sync.connect(b, provider, request.POST.get("token", ""))
                messages.success(request, f"{integ.get_provider_display()} ulandi. Endi ma'lumotlarni yuklang")
            elif action == "sync" and provider in ("moysklad", "billz"):
                integ = Integration.objects.filter(business=b, provider=provider).exclude(token_enc="").first()
                if not integ:
                    raise IntegrationError("Avval ulang")
                r = sync.run(integ)
                messages.success(request, f"Yuklandi: {r['products']} mahsulot, {r['sales']} savdo qatori")
            elif action == "disconnect" and provider in ("moysklad", "billz"):
                sync.disconnect(b, provider)
                messages.success(request, "Ulanish o'chirildi, kalit o'chirib tashlandi")
            elif action == "onec":
                files = {k: request.FILES.get(k) for k in ("import_xml", "offers_xml", "sales")}
                if any(f and f.size > MAX_UPLOAD for f in files.values()):
                    raise IntegrationError("Fayl juda katta (25 MB dan oshmasin)")
                r = sync.onec_upload(
                    b, files["import_xml"].read() if files["import_xml"] else None,
                    files["offers_xml"].read() if files["offers_xml"] else None,
                    (files["sales"].name, files["sales"].read()) if files["sales"] else None)
                messages.success(request, f"1C: {r['products']} mahsulot, {r['sales']} savdo qatori yuklandi"
                                          + (f", {r['skipped']} qator o'tkazib yuborildi" if r["skipped"] else ""))
        except IntegrationError as e:
            messages.error(request, str(e))
        return redirect("integrations")
    items = {i.provider: i for i in Integration.objects.filter(business=b)}
    return render(request, "core/integrations.html", {"items": items, "nav": "integrations"})
