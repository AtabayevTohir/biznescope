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


# ---------------------------------------------------------------- AI layer (fake provider, no network)
from unittest import mock

from core.ai import agent as ai_agent
from core.ai import notebook as ai_notebook
from core.ai import provider as ai_provider
from core.models import ChatMessage, PurchaseOrder
from core.services import purchasing


class FakeProvider:
    """Calls one tool on the first turn, then answers from its result."""
    name = "fake"

    def __init__(self, calls):
        self.calls = calls
        self.turn = 0
        self.seen = []

    def chat(self, system, messages, tools):
        self.seen.append(messages[-1])
        self.turn += 1
        if self.turn == 1 and self.calls:
            return {"role": "assistant", "text": "", "tool_calls": self.calls, "raw": None}
        last = messages[-1]
        return {"role": "assistant", "text": f"Javob: {list(last.get('results', [{}])[0].get('result', {}).keys())[:2]}",
                "tool_calls": []}


class AgentTests(TestCase):
    def setUp(self):
        _, self.b = make_shop()
        self.p = make_product(self.b, sku="XUDI", stock=4)
        self.p.name = "Erkaklar xudisi"
        self.p.save()
        fill_history(self.b, self.p, 120, base=6)

    def test_tool_loop_and_cards(self):
        fake = FakeProvider([{"id": "c1", "name": "product_details", "args": {"query": "xudi"}}])
        with mock.patch.object(ai_provider, "get_provider", return_value=fake):
            msg = ai_agent.ask(self.b, "Xudi qachon tugaydi?")
        self.assertEqual(msg.tools_used, ["product_details"])
        self.assertEqual(msg.cards[0]["title"], "Erkaklar xudisi")
        self.assertEqual(ChatMessage.objects.filter(business=self.b).count(), 2)
        # the tool result was fed back to the model
        self.assertEqual(fake.seen[-1]["role"], "tool")
        self.assertTrue(fake.seen[-1]["results"][0]["result"]["found"])

    def test_unknown_args_are_dropped(self):
        data, _ = __import__("core.ai.tools", fromlist=["run"]).run(self.b, "get_overview", {"period": "7d", "evil": 1})
        self.assertIn("revenue_som", data)

    def test_fallback_without_key(self):
        with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "", "AI_PROVIDER": "gemini"}):
            msg = ai_agent.ask(self.b, "Bu oy qaysi mahsulot eng ko'p foyda keltirdi?")
        self.assertTrue(msg.provider.startswith("offline"))
        self.assertIn("Erkaklar xudisi", msg.content)

    def test_agent_draft_is_only_a_draft(self):
        fake = FakeProvider([{"id": "c1", "name": "draft_purchase_order",
                              "args": {"items": [{"product": "xudi", "quantity": 40}]}}])
        with mock.patch.object(ai_provider, "get_provider", return_value=fake):
            ai_agent.ask(self.b, "Buyurtma tayyorla")
        po = PurchaseOrder.objects.get(business=self.b)
        self.assertEqual(po.status, "draft")
        self.assertTrue(po.created_by_agent)
        self.assertEqual(po.lines.get().quantity, 40)

    def test_api_endpoint_and_limits(self):
        self.client.login(username="shop", password="Parol12345!")
        with mock.patch.dict("os.environ", {"GEMINI_API_KEY": ""}):
            r = self.client.post(reverse("api_assistant"), {"message": "Prognoz qanday?"}, content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["offline"])
        r = self.client.post(reverse("api_assistant"), {"message": ""}, content_type="application/json")
        self.assertEqual(r.status_code, 400)
        r = self.client.post(reverse("api_assistant"), {"message": "x" * 2000}, content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.get(reverse("assistant")).status_code, 200)

    def test_gemini_payload_shape(self):
        prov = ai_provider.GeminiProvider.__new__(ai_provider.GeminiProvider)
        contents = prov._contents([{"role": "user", "text": "salom"},
                                   {"role": "assistant", "raw": {"role": "model", "parts": [{"functionCall": {"name": "x"}, "thoughtSignature": "sig"}]}},
                                   {"role": "tool", "results": [{"id": "1", "name": "x", "result": {"a": 1}}]}])
        self.assertEqual(contents[1]["parts"][0]["thoughtSignature"], "sig")  # signatures echoed back
        self.assertEqual(contents[2]["parts"][0]["functionResponse"]["name"], "x")


class NotebookTests(TestCase):
    def setUp(self):
        _, self.b = make_shop()
        self.p = make_product(self.b, sku="HD", stock=10, price=229000)
        self.p.name = "Erkaklar xudisi"
        self.p.save()

    def _fake(self, result):
        class P:
            name = "fake"
            def extract_json(self, *a, **k):
                return result
        return P()

    def test_extract_matches_and_computes_price(self):
        jpeg = b"\xff\xd8\xff\xe0" + b"0" * 100
        result = {"entries": [{"item": "xudi qora", "quantity": 3, "unit_price": 0, "line_total": 687000},
                              {"item": "noma'lum narsa", "quantity": 1}], "unreadable_lines": 1}
        with mock.patch.object(ai_provider, "get_provider", return_value=self._fake(result)):
            d = ai_notebook.extract(self.b, jpeg)
        self.assertEqual(d["rows"][0]["product_id"], self.p.id)
        self.assertEqual(d["rows"][0]["unit_price"], "229000")
        self.assertIsNone(d["rows"][1]["product_id"])
        self.assertEqual(d["unreadable"], 1)

    def test_rejects_non_images(self):
        with self.assertRaises(ai_notebook.NotebookError):
            ai_notebook.extract(self.b, b"%PDF-1.4 not an image")

    def test_confirm_saves_only_checked_rows_and_reduces_stock(self):
        self.client.login(username="shop", password="Parol12345!")
        s = self.client.session
        s["notebook_draft"] = {"rows": [{"item": "xudi", "quantity": 3, "unit_price": "229000", "date": str(today()),
                                         "product_id": self.p.id, "confidence": 90},
                                        {"item": "xudi", "quantity": 2, "unit_price": "229000", "date": str(today()),
                                         "product_id": self.p.id, "confidence": 90}],
                               "unreadable": 0, "page_date": str(today())}
        s.save()
        r = self.client.post(reverse("notebook_confirm"), {
            "use_0": "on", "product_0": self.p.id, "qty_0": 3, "price_0": 229000, "date_0": str(today()),
            "product_1": self.p.id, "qty_1": 2, "price_1": 229000, "date_1": str(today()), "reduce_stock": "on"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Sale.objects.filter(business=self.b, source="photo").count(), 1)
        self.p.refresh_from_db()
        self.assertEqual(self.p.stock_quantity, 7)

    def test_confirm_rejects_foreign_product(self):
        _, other = make_shop("other")
        foreign = make_product(other, sku="F")
        self.client.login(username="shop", password="Parol12345!")
        s = self.client.session
        s["notebook_draft"] = {"rows": [{"item": "x", "quantity": 1, "unit_price": "1", "date": str(today()),
                                         "product_id": foreign.id, "confidence": 90}], "unreadable": 0, "page_date": str(today())}
        s.save()
        self.client.post(reverse("notebook_confirm"), {"use_0": "on", "product_0": foreign.id, "qty_0": 1,
                                                       "price_0": 1, "date_0": str(today())})
        self.assertFalse(Sale.objects.filter(product=foreign).exists())


class PurchaseOrderTests(TestCase):
    def setUp(self):
        _, self.b = make_shop()
        self.p = make_product(self.b, sku="HD", stock=5)

    def test_full_lifecycle_restocks(self):
        po = purchasing.draft(self.b, items=[(self.p, 20, "test")])
        with self.assertRaises(purchasing.POError):
            purchasing.receive(po)  # cannot receive a draft
        purchasing.approve(po)
        purchasing.mark_sent(po)
        purchasing.receive(po)
        self.p.refresh_from_db()
        self.assertEqual(self.p.stock_quantity, 25)
        self.assertEqual(po.status, "received")

    def test_views_and_isolation(self):
        po = purchasing.draft(self.b, items=[(self.p, 10, "")])
        _, other = make_shop("other")
        self.client.login(username="other", password="Parol12345!")
        self.assertEqual(self.client.get(reverse("po_detail", args=[po.pk])).status_code, 404)
        self.client.logout()
        self.client.login(username="shop", password="Parol12345!")
        self.assertEqual(self.client.get(reverse("po_detail", args=[po.pk])).status_code, 200)
        self.client.post(reverse("po_detail", args=[po.pk]), {"action": "save", f"qty_{po.lines.get().pk}": "12", "supplier": ""})
        self.assertEqual(po.lines.get().quantity, 12)
        self.client.post(reverse("po_detail", args=[po.pk]), {"action": "approve"})
        po.refresh_from_db()
        self.assertEqual(po.status, "approved")
        self.assertEqual(self.client.get(reverse("po_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("notebook")).status_code, 200)


class GeminiFallbackTests(TestCase):
    def _provider(self):
        import os
        from unittest import mock
        from core.ai import provider as p
        env = {"GEMINI_API_KEY": "test", "GEMINI_MODEL": "m1", "GEMINI_FALLBACK_MODELS": "m2,m3"}
        with mock.patch.dict(os.environ, env):
            return p, p.GeminiProvider()

    def test_overloaded_model_falls_back_and_sticks(self):
        from unittest import mock
        p, prov = self._provider()
        calls = []
        ok = {"candidates": [{"content": {"role": "model", "parts": [{"text": "salom"}]}}]}

        def fake_post(url, body, headers):
            calls.append(url.split("/models/")[1].split(":")[0])
            if "m1" in url:
                raise p.AIError("busy", 503)
            return ok

        with mock.patch.object(p, "_post", fake_post), mock.patch.object(p.time, "sleep"):
            out = prov.chat("sys", [{"role": "user", "text": "hi"}], [])
            self.assertEqual(out["text"], "salom")
            self.assertEqual(calls, ["m1", "m1", "m2"])
            prov.chat("sys", [{"role": "user", "text": "hi"}], [])
            self.assertEqual(calls[-1], "m2")

    def test_auth_error_is_not_retried(self):
        from unittest import mock
        p, prov = self._provider()
        calls = []

        def fake_post(url, body, headers):
            calls.append(url)
            raise p.AIError("bad key", 403)

        with mock.patch.object(p, "_post", fake_post):
            with self.assertRaises(p.AIError):
                prov.chat("sys", [{"role": "user", "text": "hi"}], [])
        self.assertEqual(len(calls), 1)


class AnthropicChainTests(TestCase):
    def _env(self, **extra):
        env = {"ANTHROPIC_API_KEY": "a", "GEMINI_API_KEY": "g", "AI_PROVIDER": "anthropic,gemini"}
        env.update(extra)
        return env

    def test_haiku_tool_loop_round_trip(self):
        import json, os
        from unittest import mock
        from core.ai import provider as p
        sent = []
        replies = [
            {"content": [{"type": "text", "text": "Tekshiraman"},
                         {"type": "tool_use", "id": "tu_1", "name": "get_overview", "input": {"period": "30d"}}]},
            {"content": [{"type": "text", "text": "Tushum 10 mln so'm"}]},
        ]

        def fake_post(url, body, headers):
            self.assertIn("anthropic.com", url)
            self.assertEqual(headers["anthropic-version"], "2023-06-01")
            sent.append(json.loads(json.dumps(body)))
            return replies[len(sent) - 1]

        with mock.patch.dict(os.environ, self._env()), mock.patch.object(p, "_post", fake_post):
            prov = p.get_provider()
            msgs = [{"role": "user", "text": "Qanday?"}]
            tools = [{"name": "get_overview", "description": "d", "parameters": {"type": "object", "properties": {}}}]
            r1 = prov.chat("sys", msgs, tools)
            self.assertEqual(r1["tool_calls"][0]["args"], {"period": "30d"})
            msgs += [r1, {"role": "tool", "results": [{"id": "tu_1", "name": "get_overview", "result": {"x": 1}}]}]
            r2 = prov.chat("sys", msgs, tools)
        self.assertEqual(r2["text"], "Tushum 10 mln so'm")
        self.assertEqual(prov.name, "anthropic")
        second = sent[1]["messages"]
        self.assertEqual(second[1]["content"][1]["type"], "tool_use")
        self.assertEqual(second[2]["content"][0]["tool_use_id"], "tu_1")
        self.assertEqual(sent[0]["tools"][0]["input_schema"]["type"], "object")

    def test_falls_back_to_gemini_when_claude_fails(self):
        import os
        from unittest import mock
        from core.ai import provider as p
        ok = {"candidates": [{"content": {"role": "model", "parts": [{"text": "gemini javobi"}]}}]}

        def fake_post(url, body, headers):
            if "anthropic.com" in url:
                raise p.AIError("auth", 401)
            return ok

        with mock.patch.dict(os.environ, self._env()), mock.patch.object(p, "_post", fake_post):
            prov = p.get_provider()
            out = prov.chat("sys", [{"role": "user", "text": "hi"}], [])
        self.assertEqual(out["text"], "gemini javobi")
        self.assertEqual(prov.name, "gemini")

    def test_heic_photo_goes_to_gemini(self):
        import os
        from unittest import mock
        from core.ai import provider as p
        urls = []
        ok = {"candidates": [{"content": {"parts": [{"text": '{"entries": []}'}]}}]}

        def fake_post(url, body, headers):
            urls.append(url)
            return ok

        with mock.patch.dict(os.environ, self._env()), mock.patch.object(p, "_post", fake_post):
            out = p.get_provider().extract_json("read", b"x", "image/heic", {"type": "object"})
        self.assertEqual(out, {"entries": []})
        self.assertTrue(all("googleapis" in u for u in urls))

    def test_single_key_needs_no_chain(self):
        import os
        from unittest import mock
        from core.ai import provider as p
        env = {"GEMINI_API_KEY": "g", "ANTHROPIC_API_KEY": "", "AI_PROVIDER": "anthropic,gemini"}
        with mock.patch.dict(os.environ, env):
            self.assertIsInstance(p.get_provider(), p.GeminiProvider)


class InventoryToolTests(TestCase):
    def test_inventory_summary_values(self):
        from core.ai import tools
        _, b = make_shop("inv")
        make_product(b, "A", stock=10, price=100000, cost=60000)
        make_product(b, "B", stock=0)
        make_product(b, "C", stock=3, price=50000, cost=30000)
        data, card = tools.inventory_summary(b)
        self.assertEqual(data["stock_value_at_selling_price_som"], 1150000)
        self.assertEqual(data["stock_value_at_cost_som"], 690000)
        self.assertEqual(data["out_of_stock_count"], 1)
        self.assertEqual(data["low_stock"], ["Mahsulot C"])
        self.assertEqual(card["type"], "stats")
        self.assertIn("inventory_summary", [d["name"] for d in tools.declarations()])

    def test_stock_value_question_fallback(self):
        from core.ai import agent
        self.assertEqual(agent.detect_intent("nichcha somlik tovarimiz bor sotiladigan"), "stock_value")
        _, b = make_shop("inv2")
        make_product(b, "A", stock=10, price=100000, cost=60000)
        text, cards, used = agent.run_fallback(b, "stock_value")
        self.assertIn("1 000 000", text)

    def test_empty_turn_is_retried_then_falls_back(self):
        from unittest import mock
        from core.ai import agent, provider as ai
        _, b = make_shop("inv3")
        empty = {"role": "assistant", "text": "", "tool_calls": [], "raw": None}

        class P:
            name = "anthropic"
            calls = 0
            def chat(self, *a):
                P.calls += 1
                return empty

        with mock.patch.object(ai, "get_provider", lambda: P()):
            with self.assertRaises(ai.AIError):
                agent.run_llm(b, "salom")
        self.assertEqual(P.calls, 2)


class RunwayTests(TestCase):
    def test_walks_daily_forecast(self):
        from datetime import date
        from core.services.analytics import _runway
        start = date(2026, 12, 20)
        # weekend days sell more: 10 units last 2 days of [2,2,6,6,...]
        days, when = _runway(10, [2, 2, 6, 6, 2, 2, 2], 3, start)
        self.assertAlmostEqual(days, 3 + 0, places=1)  # 2+2+6 = 10 -> runs out end of day 3
        self.assertEqual(when, date(2026, 12, 23))
        self.assertEqual(_runway(0, [1], 1, start), (0.0, start))
        self.assertEqual(_runway(5, [], 0, start), (None, None))
        days, _ = _runway(100, [1] * 30, 1, start)  # beyond the horizon continues at the average pace
        self.assertAlmostEqual(days, 100)

    def test_soldout_days_do_not_dilute_average(self):
        from core.models import StockoutDay
        from core.services.analytics import product_metrics
        _, b = make_shop("rw")
        p = make_product(b, "R", stock=30)
        d = today()
        for i in range(10):  # sold 3/day for 10 days, sold out the other 20 days
            s = Sale(business=b, product=p, date=d - timedelta(days=i), quantity=3, unit_price=p.selling_price,
                     unit_cost=p.purchase_cost, order_ref=f"R{i}", source="demo")
            s.compute_totals(); s.save()
        for i in range(10, 30):
            StockoutDay.objects.create(product=p, date=d - timedelta(days=i))
        m = product_metrics(b)[p.id]
        self.assertAlmostEqual(m["daily"], 3.0)
        self.assertAlmostEqual(m["days_left"], 10.0)


class PartnerAdviceTests(TestCase):
    def setUp(self):
        _, self.b = make_shop("pa")
        self.kepka = Product.objects.create(business=self.b, name="Kepka", sku="K", category="Aksessuarlar",
                                            selling_price=Decimal(69000), purchase_cost=Decimal(40000), stock_quantity=300)
        self.xudi = Product.objects.create(business=self.b, name="Erkaklar xudisi", sku="X", category="Erkaklar",
                                           selling_price=Decimal(229000), purchase_cost=Decimal(120000), stock_quantity=5)
        PartnerProfile.objects.create(display_name="Bozor", business_type="clothing", region="khorezm", role="retailer",
                                      needs="futbolka, kepka", is_demo=True)
        PartnerProfile.objects.create(display_name="Tekstil", business_type="clothing", region="khorezm", role="manufacturer",
                                      offers="xudi, futbolka", is_demo=True)
        PartnerProfile.objects.create(display_name="Moda", business_type="clothing", region="tashkent", role="wholesaler",
                                      offers="ayollar shimi", is_demo=True)

    def test_slow_stock_goes_to_partner_who_needs_it(self):
        from core.services.partner_advice import Advisor
        a = Advisor(self.b).for_slow(self.kepka)
        self.assertEqual((a["kind"], a["partner"].display_name), ("sell", "Bozor"))

    def test_low_stock_matches_supplier_by_word_stem(self):
        from core.services.partner_advice import Advisor
        a = Advisor(self.b).for_low(self.xudi)  # "xudisi" must match the tag "xudi"
        self.assertEqual((a["kind"], a["partner"].display_name), ("buy", "Tekstil"))

    def test_generic_words_do_not_match(self):
        from core.services.partner_advice import Advisor
        p = Product.objects.create(business=self.b, name="Ayollar bluzkasi", sku="B", category="Ayollar",
                                   selling_price=Decimal(1), purchase_cost=Decimal(1), stock_quantity=1)
        self.assertIsNone(Advisor(self.b).for_low(p))  # "ayollar" alone is not a match for "ayollar shimi"

    def test_partner_request_returns_to_dashboard(self):
        self.client.login(username="pa", password="Parol12345!")
        other = PartnerProfile.objects.get(display_name="Bozor")
        r = self.client.post(reverse("partner_request", args=[other.pk]), {"next": "/dashboard/", "message": "salom"})
        self.assertRedirects(r, "/dashboard/", fetch_redirect_response=False)
        r = self.client.post(reverse("partner_request", args=[other.pk]), {"next": "https://evil.example/"})
        self.assertRedirects(r, reverse("matching"), fetch_redirect_response=False)


class MarketTests(TestCase):
    def setUp(self):
        from core.models import Listing
        self.ua, self.a = make_shop("shopa")
        self.ub, self.b = make_shop("shopb")
        _, self.c = make_shop("shopc")
        self.a_xudi = Product.objects.create(business=self.a, name="Erkaklar xudisi", sku="AX", category="Erkaklar",
                                             selling_price=Decimal(229000), purchase_cost=Decimal(120000), stock_quantity=5)
        self.b_xudi = Product.objects.create(business=self.b, name="Xudi qora", sku="BX", category="Kiyim",
                                             selling_price=Decimal(200000), purchase_cost=Decimal(90000), stock_quantity=100)
        self.sell = Listing.objects.create(business=self.b, kind="sell", product=self.b_xudi, title="Xudi", quantity=50,
                                           price=Decimal(110000), min_order=5, delivery_days=1)

    def test_full_deal_moves_stock_on_both_sides(self):
        from core.services import market as m
        d = m.make_offer(self.a, self.sell, 10, 100000, 1, "salom", self.a_xudi)
        self.assertEqual((d.buyer, d.seller, d.status), (self.a, self.b, "offer"))
        with self.assertRaises(m.MarketError):
            m.accept(self.a, d)                       # cannot accept your own terms
        d = m.counter(self.b, d, 10, 105000, 1, "o'rtasi")
        with self.assertRaises(m.MarketError):
            m.counter(self.b, d, 10, 104000, 1)       # not your turn
        d = m.accept(self.a, d)
        self.sell.refresh_from_db()
        self.assertEqual((d.status, self.sell.quantity), ("accepted", 40))
        with self.assertRaises(m.MarketError):
            m.ship(self.a, d)                          # buyer cannot ship
        d = m.ship(self.b, d)
        self.b_xudi.refresh_from_db()
        self.assertEqual(self.b_xudi.stock_quantity, 90)
        d = m.receive(self.a, d)
        self.a_xudi.refresh_from_db()
        self.assertEqual((d.status, self.a_xudi.stock_quantity), ("completed", 15))
        self.assertEqual([e.action for e in d.events.all()], ["offer", "counter", "accept", "ship", "receive"])
        self.assertEqual(m.completed_count({self.b.pk})[self.b.pk], 1)

    def test_limits_and_cancel_returns_quantity(self):
        from core.services import market as m
        with self.assertRaises(m.MarketError):
            m.make_offer(self.a, self.sell, 2, 110000, 1)      # below min order
        with self.assertRaises(m.MarketError):
            m.make_offer(self.a, self.sell, 51, 110000, 1)     # more than listed
        with self.assertRaises(m.MarketError):
            m.make_offer(self.b, self.sell, 10, 110000, 1)     # own listing
        d = m.make_offer(self.a, self.sell, 20, 110000, 1)
        d = m.accept(self.b, d)
        self.sell.refresh_from_db()
        self.assertEqual(self.sell.quantity, 30)
        m.cancel(self.a, d)
        self.sell.refresh_from_db()
        self.assertEqual((self.sell.quantity, self.sell.status), (50, "active"))

    def test_buyers_ranked_and_split_is_only_a_suggestion(self):
        from core.models import Deal, Listing
        from core.services import market as m
        Listing.objects.create(business=self.b, kind="buy", title="Xudi", quantity=19, price=Decimal(100000))
        Listing.objects.create(business=self.c, kind="buy", title="Xudi qishki", quantity=20, price=Decimal(105000))
        rows, left = m.find_buyers(self.a, self.a_xudi, qty=44)
        self.assertEqual(sorted(r["suggested_qty"] for r in rows), [19, 20])
        self.assertEqual(left, 5)
        self.assertTrue(all(r["reasons"] for r in rows))
        self.assertFalse(Deal.objects.exists())

    def test_third_party_cannot_see_deal_and_pages_render(self):
        from core.services import market as m
        d = m.make_offer(self.a, self.sell, 10, 100000, 1)
        self.client.login(username="shopa", password="Parol12345!")
        for name, args in [("market", []), ("market_mine", []), ("deals", []), ("listing_create", []),
                           ("listing_detail", [self.sell.pk]), ("deal_room", [d.pk]), ("products", []),
                           ("product_edit", [self.a_xudi.pk]), ("dashboard", [])]:
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 200, name)
        self.assertEqual(self.client.get(reverse("market") + "?q=xudi").status_code, 200)
        self.client.logout()
        User.objects.filter(username="shopc").update()
        self.client.login(username="shopc", password="Parol12345!")
        self.assertEqual(self.client.get(reverse("deal_room", args=[d.pk])).status_code, 404)
        r = self.client.post(reverse("deal_room", args=[d.pk]), {"action": "accept"})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.client.get(reverse("listing_edit", args=[self.sell.pk])).status_code, 404)

    def test_offer_through_page_and_badge_for_other_side(self):
        self.client.login(username="shopa", password="Parol12345!")
        r = self.client.post(reverse("listing_detail", args=[self.sell.pk]),
                             {"quantity": 10, "unit_price": 100000, "delivery_days": 1, "note": "salom"})
        self.assertEqual(r.status_code, 302)
        self.client.logout()
        self.client.login(username="shopb", password="Parol12345!")
        r = self.client.get(reverse("market"))
        self.assertEqual(r.context["market_count"], 1)

    def test_demo_partner_answers_by_itself(self):
        from core.services import market as m
        prof = PartnerProfile.objects.create(display_name="Demo Tekstil", business_type="clothing", region="khorezm",
                                             role="manufacturer", offers="xudi", is_demo=True, business=self.b)
        with self.captureOnCommitCallbacks(execute=True):
            d = m.make_offer(self.a, self.sell, 10, 100000, 1)    # 91% of price -> counter at the middle
        d.refresh_from_db()
        self.assertEqual((d.status, int(d.unit_price), d.terms_by), ("offer", 105000, self.b))
        with self.captureOnCommitCallbacks(execute=True):
            m.accept(self.a, d)                                   # demo seller ships right after agreement
        d.refresh_from_db()
        self.assertEqual(d.status, "shipped")

    def test_listing_form_blocks_selling_more_than_stock(self):
        self.client.login(username="shopa", password="Parol12345!")
        r = self.client.post(reverse("listing_create"), {"kind": "sell", "product": self.a_xudi.pk, "title": "Xudi",
                                                         "quantity": 50, "unit": "dona", "price": 100000, "min_order": 1,
                                                         "delivery_days": 1})
        self.assertEqual(r.status_code, 200)
        self.assertIn("Omboringizda 5", r.content.decode())


class IntegrationTests(TestCase):
    def setUp(self):
        self.user, self.b = make_shop("integ")
        self.today = today()

    # ---------- MoySklad
    def _ms_responses(self):
        d = self.today.isoformat()
        def fake(method, url, headers=None, body=None, timeout=None, retries=2):
            self.assertTrue(headers["Authorization"].startswith("Bearer "))
            if "/context/employee" in url:
                return {"name": "Ali"}
            if "/entity/assortment" in url:
                return {"meta": {"size": 2}, "rows": [
                    {"id": "p1", "meta": {"type": "product"}, "name": "Xudi qora", "article": "XQ-1",
                     "barcodes": [{"ean13": "4780000000011"}], "salePrices": [{"value": 22000000}],
                     "buyPrice": {"value": 12000000}, "stock": 7, "pathName": "Kiyim/Xudi", "uom": {"name": "dona"}},
                    {"id": "p2", "meta": {"type": "product"}, "name": "Kepka", "code": "KP",
                     "salePrices": [{"value": 6900000}], "buyPrice": {"value": 0}, "stock": 40}]}
            if "/entity/retaildemand" in url:
                return {"meta": {"size": 1}, "rows": [{"name": "00001", "moment": f"{d} 10:00:00.000", "positions": {"rows": [
                    {"quantity": 2, "price": 22000000, "discount": 10, "assortment": {"id": "p1"}},
                    {"quantity": 1, "price": 6900000, "discount": 0, "assortment": {"meta": {"href": "https://x/entity/product/p2"}}}]}}]}
            if "/entity/demand" in url:
                return {"meta": {"size": 0}, "rows": []}
            raise AssertionError(url)
        return fake

    def test_moysklad_connect_sync_and_resync_does_not_double(self):
        from unittest import mock
        from core.models import Integration
        from core.services.integrations import common, sync
        with mock.patch.object(common, "http_json", self._ms_responses()), \
             mock.patch("core.services.integrations.moysklad.http_json", self._ms_responses()):
            integ = sync.connect(self.b, "moysklad", "secret-token-123456")
            self.assertNotIn("secret-token", integ.token_enc)          # stored encrypted
            self.assertEqual(integ.token_hint, "…3456")
            r = sync.run(integ)
            r2 = sync.run(Integration.objects.get(pk=integ.pk))
        self.assertEqual((r["products"], r["sales"], r2["sales"]), (2, 2, 2))
        p = self.b.products.get(external_ref="moysklad:p1")
        self.assertEqual((p.stock_quantity, int(p.selling_price), int(p.purchase_cost), p.barcode), (7, 220000, 120000, "4780000000011"))
        self.assertEqual(self.b.sales.filter(source="moysklad").count(), 2)        # not 4 after the re-sync
        s = self.b.sales.get(product=p, source="moysklad")
        self.assertEqual(int(s.total_revenue), 396000)                            # 2 × 220 000 − 10 %

    def test_bad_key_is_not_saved(self):
        from unittest import mock
        from core.models import Integration
        from core.services.integrations import sync
        from core.services.integrations.common import IntegrationError
        def deny(*a, **k):
            raise IntegrationError("Kalit noto'g'ri yoki ruxsat yetarli emas (tizim kirishni rad etdi)")
        with mock.patch("core.services.integrations.moysklad.http_json", deny):
            with self.assertRaises(IntegrationError):
                sync.connect(self.b, "moysklad", "wrong-token-000000")
        self.assertFalse(Integration.objects.exists())

    # ---------- BILLZ
    def test_billz_products_and_sales_report(self):
        import gzip, json
        from unittest import mock
        from core.services.integrations import billz, sync
        d = self.today.isoformat()
        def fake(method, url, headers=None, body=None, timeout=None, retries=2):
            if url.endswith("/v1/auth/login"):
                return {"data": {"access_token": "acc"}}
            self.assertEqual(headers["platform-id"], billz.PLATFORM_ID)
            if "/v1/shop" in url:
                return {"shops": [{"id": "s1", "name": "Do'kon 1"}]}
            if "/v2/products" in url:
                return {"count": 1, "products": [{"id": "b1", "name": "Shakar 1 kg", "sku": "SH1", "barcode": "478111",
                        "categories": [{"name": "Oziq-ovqat"}], "measurement_unit": {"short_name": "kg"},
                        "shop_measurement_values": [{"shop_id": "s1", "active_measurement_value": 25}],
                        "shop_prices": [{"shop_id": "s1", "retail_price": 15000, "supply_price": 12500}]}]}
            if "/report-export/product-general" in url:
                self.assertEqual(body["detalization"], "day")
                return {"data": {"url": "https://files.example/r.json.gz"}}
            raise AssertionError(url)
        report = gzip.compress(json.dumps({"rows_count": 1, "rows": [
            {"date": d, "product_sku": "SH1", "product_barcode": "478111", "net_sold_measurement_value": 4,
             "net_sales": 60000, "sold_supply_sum": 50000}]}).encode())
        with mock.patch.object(billz, "http_json", fake), mock.patch.object(billz, "http_bytes", lambda *a, **k: report):
            integ = sync.connect(self.b, "billz", "billz-secret-key-1")
            r = sync.run(integ)
        p = self.b.products.get(external_ref="billz:b1")
        self.assertEqual((r["sales"], p.stock_quantity, p.unit), (1, 25, "kg"))
        s = self.b.sales.get(source="billz")
        self.assertEqual((s.quantity, int(s.total_revenue), int(s.total_cost)), (4, 60000, 50000))

    # ---------- 1C
    def test_onec_commerceml_and_excel_sales(self):
        import io
        from openpyxl import Workbook
        from core.services.integrations import sync
        imp = """<?xml version="1.0" encoding="UTF-8"?>
<КоммерческаяИнформация xmlns="urn:1C.ru:commerceml_2" ВерсияСхемы="2.05"><Классификатор><Группы>
<Группа><Ид>g1</Ид><Наименование>Ichimliklar</Наименование></Группа></Группы></Классификатор>
<Каталог><Товары><Товар><Ид>t1</Ид><Артикул>CH-1</Артикул><Наименование>Choy ko'k</Наименование>
<Штрихкод>478222</Штрихкод><Группы><Ид>g1</Ид></Группы><БазоваяЕдиница>шт</БазоваяЕдиница></Товар></Товары></Каталог>
</КоммерческаяИнформация>""".encode()
        off = """<?xml version="1.0" encoding="UTF-8"?><КоммерческаяИнформация><ПакетПредложений><Предложения>
<Предложение><Ид>t1</Ид><Цены><Цена><ЦенаЗаЕдиницу>9500</ЦенаЗаЕдиницу></Цена></Цены><Количество>30</Количество></Предложение>
</Предложения></ПакетПредложений></КоммерческаяИнформация>""".encode()
        wb = Workbook(); ws = wb.active
        ws.append(["Продажи за период"]); ws.append([])
        ws.append(["Дата", "Номенклатура", "Артикул", "Количество", "Сумма"])
        ws.append([self.today.strftime("%d.%m.%Y"), "Choy ko'k", "CH-1", 3, 28500])
        ws.append([self.today.strftime("%d.%m.%Y"), "Non yangi", "", 10, 30000])
        ws.append(["Итого", "", "", 13, 58500])
        buf = io.BytesIO(); wb.save(buf)
        r = sync.onec_upload(self.b, imp, off, ("sotuv.xlsx", buf.getvalue()))
        p = self.b.products.get(external_ref="onec:t1")
        self.assertEqual((p.category, p.stock_quantity, int(p.selling_price)), ("Ichimliklar", 30, 9500))
        self.assertEqual(r["sales"], 2)                                 # total row skipped, new product by name created
        self.assertTrue(self.b.products.filter(name="Non yangi").exists())

    def test_onec_rejects_xml_entities(self):
        from core.services.integrations import onec
        from core.services.integrations.common import IntegrationError
        evil = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x>&e;</x>'
        with self.assertRaises(IntegrationError):
            onec.parse_commerceml(evil, None)

    def test_csv_cp1251_sales(self):
        from core.services.integrations import onec
        text = f"Дата;Номенклатура;Количество;Сумма\n{self.today.strftime('%d.%m.%Y')};Шакар;2;25000\n"
        rows, skipped = onec.parse_sales_table("s.csv", text.encode("cp1251"))
        self.assertEqual((len(rows), rows[0]["name"], int(rows[0]["revenue"])), (1, "Шакар", 25000))

    def test_page_and_isolation(self):
        from core.models import Integration
        from core.services.integrations.common import encrypt
        _, other = make_shop("integ2")
        Integration.objects.create(business=other, provider="moysklad", token_enc=encrypt("other-token-xyz"), token_hint="…-xyz")
        self.client.login(username="integ", password="Parol12345!")
        r = self.client.get(reverse("integrations"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "…-xyz")                              # another shop's connection is invisible
        r = self.client.post(reverse("integrations"), {"action": "sync", "provider": "moysklad"}, follow=True)
        self.assertContains(r, "Avval ulang")
