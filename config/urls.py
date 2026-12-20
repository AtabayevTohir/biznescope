from django.contrib import admin
from django.conf import settings
from django.contrib.auth import views as auth_views
from django.urls import include, path
from rest_framework.routers import DefaultRouter

from core import api, ops, views, views_ai, views_integrations, views_market
from core.security import ThrottledLoginView

router = DefaultRouter()
router.register("products", api.ProductViewSet, basename="api-products")

urlpatterns = [
    path("", views.landing, name="landing"),
    path("kirish/", ThrottledLoginView.as_view(), name="login"),
    path("chiqish/", auth_views.LogoutView.as_view(), name="logout"),
    path("royxatdan-otish/", views.register, name="register"),
    path("boshlash/", views.onboarding, name="onboarding"),

    path("dashboard/", views.dashboard, name="dashboard"),
    path("mahsulotlar/", views.products, name="products"),
    path("mahsulotlar/yangi/", views.product_form, name="product_create"),
    path("mahsulotlar/<int:pk>/", views.product_form, name="product_edit"),
    path("mahsulotlar/<int:pk>/ochirish/", views.product_delete, name="product_delete"),
    path("mahsulotlar/<int:pk>/kirim/", views.product_restock, name="product_restock"),

    path("savdolar/", views.sales, name="sales"),
    path("savdolar/yangi/", views.sale_create, name="sale_create"),
    path("savdolar/<int:pk>/ochirish/", views.sale_delete, name="sale_delete"),
    path("savdolar/eksport.csv", views.export_sales, name="export_sales"),
    path("kassa/", views.pos, name="pos"),
    path("import/", views.import_csv, name="import"),
    path("import/shablon.csv", views.import_template, name="import_template"),

    path("yordamchi/", views_ai.assistant, name="assistant"),
    path("yordamchi/tozalash/", views_ai.assistant_clear, name="assistant_clear"),
    path("api/assistant/", views_ai.assistant_api, name="api_assistant"),
    path("daftar/", views_ai.notebook_upload, name="notebook"),
    path("daftar/tasdiqlash/", views_ai.notebook_confirm, name="notebook_confirm"),
    path("daftar/bekor/", views_ai.notebook_discard, name="notebook_discard"),
    path("buyurtmalar/", views_ai.po_list, name="po_list"),
    path("buyurtmalar/yangi/", views_ai.po_create, name="po_create"),
    path("buyurtmalar/<int:pk>/", views_ai.po_detail, name="po_detail"),
    path("prognoz/", views.forecast, name="forecast"),
    path("tavsiyalar/", views.recs, name="recommendations"),
    path("tavsiyalar/<int:pk>/bajarildi/", views.rec_done, name="rec_done"),
    path("reyting/", views.ranking, name="ranking"),
    path("ulanishlar/", views_integrations.integrations, name="integrations"),
    path("bozor/", views_market.market_home, name="market"),
    path("bozor/elonlarim/", views_market.market_mine, name="market_mine"),
    path("bozor/elon/yangi/", views_market.listing_form, name="listing_create"),
    path("bozor/elon/<int:pk>/", views_market.listing_detail, name="listing_detail"),
    path("bozor/elon/<int:pk>/tahrir/", views_market.listing_form, name="listing_edit"),
    path("bozor/bitimlar/", views_market.deals, name="deals"),
    path("bozor/bitim/<int:pk>/", views_market.deal_room, name="deal_room"),
    path("hamkorlar/", views.matching, name="matching"),
    path("hamkorlar/<int:pk>/sorov/", views.partner_request, name="partner_request"),
    path("hamkorlar/sorov/<int:pk>/javob/", views.partner_respond, name="partner_respond"),
    path("sozlamalar/", views.business_settings, name="settings"),
    path("sozlamalar/xarajat/<int:pk>/ochirish/", views.expense_delete, name="expense_delete"),

    path("api/", include(router.urls)),
    path("api/dashboard/series/", api.dashboard_series, name="api_series"),
    path("api/forecast/chart/", api.forecast_chart, name="api_forecast_chart"),
    path("api/forecast/product/<int:pk>/", api.product_forecast, name="api_product_forecast"),
    path("api/lookup/", api.lookup, name="api_lookup"),
    path("api/search/", api.search, name="api_search"),
    path("api/orders/", api.create_order, name="api_order"),
    path(settings.ADMIN_PATH, admin.site.urls),
    path("ops/setup/", ops.setup, name="ops_setup"),
    path("ops/bootstrap/<str:step>/", ops.bootstrap, name="ops_bootstrap"),
]
