import io
from datetime import timedelta
from decimal import Decimal

import numpy as np
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from core.models import Benchmark, Business, PartnerProfile, PartnershipRequest, Product, Sale, StockoutDay
from core.services import benchmark, forecasting, importers, recommendations
from core.services.analytics import dashboard, today
from core.services.sales import StockError, record_order


def make_shop(username="shop", btype="clothing"):
    u = User.objects.create_user(username, password="Parol12345!")
    b = Business.objects.create(owner=u, name=f"{username} do'kon", business_type=btype, region="khorezm")
    return u, b


def make_product(b, sku="P1", stock=100, price=100000, cost=60000, barcode=""):
    return Product.objects.create(business=b, name=f"Mahsulot {sku}", sku=sku, category="Test", barcode=barcode,
                                  selling_price=Decimal(price), purchase_cost=Decimal(cost), stock_quantity=stock)


def fill_history(b, p, days=120, base=5.0, seed=1):
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(days, 0, -1):
        d = today() - timedelta(days=i)
        q = int(rng.poisson(base * (1.3 if d.weekday() >= 5 else 1.0)))
        if q:
            s = Sale(business=b, product=p, date=d, quantity=q, unit_price=p.selling_price,
                     unit_cost=p.purchase_cost, order_ref=f"T-{i}", source="demo")
            s.compute_totals()
            rows.append(s)
    Sale.objects.bulk_create(rows)


class SalesTests(TestCase):
    def test_sale_updates_stock_and_totals(self):
        _, b = make_shop()
        p = make_product(b, stock=10)
        sales = record_order(b, [{"product": p, "quantity": 3, "discount_pct": 10}], today())
        p.refresh_from_db()
        self.assertEqual(p.stock_quantity, 7)
        self.assertEqual(sales[0].total_revenue, Decimal("270000.00"))
        self.assertEqual(sales[0].gross_profit, Decimal("90000.00"))

    def test_cannot_sell_more_than_stock(self):
        _, b = make_shop()
        p = make_product(b, stock=2)
        with self.assertRaises(StockError):
            record_order(b, [{"product": p, "quantity": 3}], today())
        p.refresh_from_db()
        self.assertEqual(p.stock_quantity, 2)

    def test_stockout_recorded(self):
        _, b = make_shop()
        p = make_product(b, stock=1)
        record_order(b, [{"product": p, "quantity": 1}], today())
        self.assertTrue(StockoutDay.objects.filter(product=p, date=today()).exists())

    def test_dashboard_uses_database(self):
        _, b = make_shop()
        p = make_product(b)
        record_order(b, [{"product": p, "quantity": 2}], today())
        d = dashboard(b, "today")
        self.assertEqual(d["revenue"], Decimal("200000.00"))
        self.assertEqual(d["orders"], 1)


class AccessTests(TestCase):
    def test_owner_isolation(self):
        u1, b1 = make_shop("a")
        u2, b2 = make_shop("b")
        p2 = make_product(b2, sku="X")
        self.client.login(username="a", password="Parol12345!")
        self.assertEqual(self.client.get(reverse("product_edit", args=[p2.pk])).status_code, 404)
        self.assertEqual(self.client.get(f"/api/products/{p2.pk}/").status_code, 404)
        r = self.client.post("/api/orders/", {"items": [{"product_id": p2.pk, "quantity": 1}]},
                             content_type="application/json")
        self.assertEqual(r.status_code, 400)

    def test_pages_require_login(self):
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 302)

    def test_register_creates_business(self):
        r = self.client.post(reverse("register"), {
            "business_name": "Yangi do'kon", "business_type": "grocery", "region": "khorezm", "first_name": "Ali",
            "username": "ali", "password1": "Kuchli-parol-2026", "password2": "Kuchli-parol-2026"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Business.objects.filter(owner__username="ali", business_type="grocery").exists())

    def test_all_pages_render(self):
        _, b = make_shop()
        p = make_product(b)
        fill_history(b, p, 60)
        self.client.login(username="shop", password="Parol12345!")
        for name in ["dashboard", "products", "product_create", "sales", "sale_create", "pos", "import", "forecast",
                     "recommendations", "ranking", "matching", "settings", "onboarding"]:
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)


class AutoSkuTests(TestCase):
    def test_blank_sku_is_generated(self):
        _, b = make_shop()
        self.client.login(username="shop", password="Parol12345!")
        r = self.client.post(reverse("product_create"), {
            "name": "Ko'k ko'ylak", "sku": "", "barcode": "", "category": "Erkaklar", "size": "", "color": "",
            "unit": "dona", "selling_price": "150000", "purchase_cost": "80000", "stock_quantity": "5",
            "min_stock": "2"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Product.objects.get(business=b).sku, "ERK-0001")


class PosApiTests(TestCase):
    def test_scan_lookup_and_order(self):
        _, b = make_shop()
        p = make_product(b, barcode="4780000000017", stock=5)
        self.client.login(username="shop", password="Parol12345!")
        j = self.client.get("/api/lookup/?code=4780000000017").json()
        self.assertTrue(j["found"])
        r = self.client.post("/api/orders/", {"items": [{"product_id": p.pk, "quantity": 2}]},
                             content_type="application/json")
        self.assertEqual(r.status_code, 201)
        p.refresh_from_db()
        self.assertEqual(p.stock_quantity, 3)
        self.assertEqual(Sale.objects.get(product=p).source, "scan")


class ImportTests(TestCase):
    def test_biznescope_csv_creates_products(self):
        _, b = make_shop()
        res = importers.import_file(b, io.BytesIO(importers.TEMPLATE_CSV.encode()))
        self.assertEqual(res.fmt, "biznescope")
        self.assertEqual(res.imported, 2)
        self.assertEqual(res.products_created, 2)

    def test_bad_rows_reported(self):
        _, b = make_shop()
        csv = "date,sku,quantity,unit_price\nnot-a-date,A,1,100\n2026-01-01,B,-2,100\n"
        res = importers.import_file(b, io.BytesIO(csv.encode()))
        self.assertEqual(res.imported, 0)
        self.assertEqual(res.skipped, 2)

    def test_kaggle_store_item_shifted_to_today(self):
        _, b = make_shop(btype="grocery")
        lines = ["date,store,item,sales"]
        d0 = today().replace(year=2017) - timedelta(days=60)
        for i in range(60):
            for item in (1, 2):
                lines.append(f"{d0 + timedelta(days=i)},1,{item},{10 + i % 7}")
                lines.append(f"{d0 + timedelta(days=i)},2,{item},99")
        res = importers.import_file(b, io.BytesIO("\n".join(lines).encode()), store_filter=1)
        self.assertEqual(res.fmt, "kaggle_store_item")
        self.assertEqual(res.imported, 120)
        self.assertEqual(res.products_created, 2)
        self.assertLessEqual((today() - res.date_to).days, 8)
        self.assertEqual(res.date_to.weekday(), (d0 + timedelta(days=59)).weekday())

    def test_online_retail_skips_cancellations(self):
        _, b = make_shop()
        csv = ("Invoice,StockCode,Description,Quantity,InvoiceDate,Price,Customer ID,Country\n"
               "489434,85048,LED LIGHT,12,2010-12-01 07:45:00,6.95,13085,United Kingdom\n"
               "C489449,85048,LED LIGHT,-12,2010-12-01 10:33:00,6.95,16321,United Kingdom\n"
               "489435,22350,CAT BOWL,4,2010-12-02 07:46:00,2.55,13085,United Kingdom\n")
        res = importers.import_file(b, io.BytesIO(csv.encode()))
        self.assertEqual(res.fmt, "kaggle_online_retail")
        self.assertEqual(res.imported, 2)

    def test_upload_view(self):
        _, b = make_shop()
        self.client.login(username="shop", password="Parol12345!")
        f = SimpleUploadedFile("s.csv", importers.TEMPLATE_CSV.encode(), content_type="text/csv")
        r = self.client.post(reverse("import"), {"file": f, "shift_to_today": "on", "store": 1})
        self.assertContains(r, "Import natijasi")
        self.assertEqual(Sale.objects.filter(business=b).count(), 2)


class ForecastTests(TestCase):
    def test_forecast_non_negative_with_metrics(self):
        _, b = make_shop()
        p = make_product(b)
        fill_history(b, p, 150, base=4)
        f = forecasting.forecast_product(p)
        self.assertTrue(all(x >= 0 for x in f["daily"]))
        self.assertIsNotNone(f["mae"])
        self.assertLessEqual(f["low"], f["qty"])
        self.assertGreaterEqual(f["high"], f["qty"])
        self.assertAlmostEqual(f["qty"] / 30, 4 * (5 * 1 + 2 * 1.3) / 7, delta=1.5)

    def test_insufficient_history(self):
        _, b = make_shop()
        p = make_product(b)
        fill_history(b, p, 5)
        f = forecasting.forecast_product(p)
        self.assertEqual(f["method"], "insufficient")
        self.assertEqual(f["confidence"], "none")

    def test_holdout_does_not_leak(self):
        """Fitting must only see the training window: changing holdout values cannot change predictions."""
        import pandas as pd
        idx = pd.date_range("2025-01-01", periods=200)
        y = pd.Series(np.random.default_rng(3).poisson(5, 200).astype(float), index=idx)
        a = forecasting.backtest(y)
        y2 = y.copy()
        y2.iloc[-28:] = 1000.0
        b = forecasting.backtest(y2)
        for k in a:
            self.assertEqual(a[k]["pred"], b[k]["pred"])

    def test_stockout_days_excluded(self):
        _, b = make_shop()
        p = make_product(b)
        fill_history(b, p, 90)
        d = today() - timedelta(days=3)
        Sale.objects.filter(product=p, date=d).delete()
        StockoutDay.objects.create(product=p, date=d)
        y = forecasting.build_series(p, today() - timedelta(days=1))
        self.assertTrue(np.isnan(y[str(d)]))


class RecommendationTests(TestCase):
    def test_low_stock_fast_seller_gets_reorder(self):
        _, b = make_shop()
        p = make_product(b, stock=3)
        fill_history(b, p, 120, base=6)
        recs = recommendations.generate(b)
        reorder = [r for r in recs if r.kind == "reorder"]
        self.assertTrue(reorder)
        self.assertGreater(reorder[0].metrics["order_qty"], 100)
        self.assertEqual(reorder[0].priority, 1)

    def test_dead_stock(self):
        _, b = make_shop()
        make_product(b, sku="DEAD", stock=50)
        recs = recommendations.generate(b)
        self.assertTrue(any(r.kind == "dead_stock" for r in recs))


class BenchmarkMatchingTests(TestCase):
    def test_k_anonymity(self):
        _, b = make_shop()
        for i in range(3):
            Benchmark.objects.create(business_type="clothing", region="khorezm", peer_code=str(i), sales_growth=1,
                                     gross_margin=40, avg_order_value=1e5, inventory_turnover=4)
        self.assertFalse(benchmark.ranking(b)["enough"])
        for i in range(3, 8):
            Benchmark.objects.create(business_type="clothing", region="khorezm", peer_code=str(i), sales_growth=1,
                                     gross_margin=40, avg_order_value=1e5, inventory_turnover=4)
        self.assertTrue(benchmark.ranking(b)["enough"])

    def test_contact_hidden_until_accepted(self):
        _, b = make_shop()
        me = benchmark.ensure_profile(b)
        me.needs, me.preference = "mato, ip", "supplier"
        me.save()
        other = PartnerProfile.objects.create(display_name="Fabrika", business_type="clothing", region="khorezm",
                                              role="manufacturer", offers="mato", contact_phone="+998 90 1",
                                              is_demo=False)
        _, items = benchmark.matches(b)
        self.assertFalse(items[0]["connected"])
        self.client.login(username="shop", password="Parol12345!")
        r = self.client.get(reverse("matching"))
        self.assertNotContains(r, "+998 90 1")
        PartnershipRequest.objects.create(from_profile=me, to_profile=other, status="accepted")
        r = self.client.get(reverse("matching"))
        self.assertContains(r, "+998 90 1")


class SecurityTests(TestCase):
    def test_open_redirect_blocked(self):
        _, b = make_shop()
        p = make_product(b)
        record_order(b, [{"product": p, "quantity": 1}], today())
        s = Sale.objects.get(product=p)
        self.client.login(username="shop", password="Parol12345!")
        r = self.client.post(reverse("sale_delete", args=[s.pk]), {"next": "//evil.example/phish"})
        self.assertEqual(r["Location"], reverse("sales"))

    def test_login_lockout(self):
        make_shop()
        for _ in range(5):
            self.client.post(reverse("login"), {"username": "shop", "password": "wrong"})
        r = self.client.post(reverse("login"), {"username": "shop", "password": "Parol12345!"})
        self.assertContains(r, "daqiqadan keyin")

    def test_csv_export_neutralises_formulas(self):
        _, b = make_shop()
        p = make_product(b)
        p.name = "=HYPERLINK(\"http://x\")"
        p.save()
        record_order(b, [{"product": p, "quantity": 1}], today())
        self.client.login(username="shop", password="Parol12345!")
        body = b"".join(self.client.get(reverse("export_sales")).streaming_content
                        if hasattr(self.client.get(reverse("export_sales")), "streaming_content")
                        else [self.client.get(reverse("export_sales")).content]).decode()
        self.assertIn("'=HYPERLINK", body)

    def test_json_in_script_is_escaped(self):
        from core.templatetags.biz import json_safe
        self.assertNotIn("</script>", json_safe({"x": "</script><script>alert(1)</script>"}))

    def test_demo_usernames_reserved(self):
        r = self.client.post(reverse("register"), {
            "business_name": "X", "business_type": "grocery", "region": "khorezm", "first_name": "A",
            "username": "stylehouse", "password1": "Kuchli-parol-2026", "password2": "Kuchli-parol-2026"})
        self.assertContains(r, "Bu login band")

    def test_setup_endpoint_disabled_without_token(self):
        self.assertEqual(self.client.get("/ops/setup/").status_code, 404)

    def test_bad_filters_do_not_crash(self):
        make_shop()
        self.client.login(username="shop", password="Parol12345!")
        r = self.client.get(reverse("sales") + "?start=notadate&product=abc&source=<x>")
        self.assertEqual(r.status_code, 200)

    def test_security_headers(self):
        r = self.client.get("/")
        self.assertIn("default-src 'self'", r["Content-Security-Policy"])
        self.assertEqual(r["X-Frame-Options"], "DENY")


class BootstrapTests(TestCase):
    def test_bootstrap_off_by_default(self):
        self.assertEqual(self.client.get("/ops/bootstrap/migrate/").status_code, 404)

    def test_bootstrap_refuses_when_real_users_exist(self):
        import os
        make_shop("realshop")
        os.environ["ALLOW_BOOTSTRAP"] = "1"
        try:
            self.assertEqual(self.client.get("/ops/bootstrap/style/").status_code, 404)
        finally:
            del os.environ["ALLOW_BOOTSTRAP"]
