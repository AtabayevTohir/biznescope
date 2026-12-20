"""Create demo businesses with 16 months of synthetic but realistic sales.

Usage:  python manage.py seed_demo            (wipes and recreates demo users)

The generator is not random noise. Each product has a base demand, a yearly season curve,
a weekday rhythm, holiday bumps (Navro'z, Ramazon hayiti, Qurbon hayiti, 1-sentabr, Yangi yil),
a long-term trend, promotions that lift demand, and a simple reorder policy whose delays cause
real stockouts. Stockout days are recorded so the forecaster can ignore them.
"""
import math
import random
from datetime import date, datetime, timedelta
from decimal import Decimal

import numpy as np
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from core.models import (Benchmark, Business, Expense, InventoryMovement, PartnerProfile, PartnershipRequest,
                         Product, Sale, StockoutDay)

DEMO_PASSWORD = "Demo2026!"
HISTORY_DAYS = 487  # ~16 months, enough for one year-over-year comparison plus a holdout


def ean13(body12):
    digits = [int(c) for c in body12]
    s = sum(d * (3 if i % 2 else 1) for i, d in enumerate(digits))
    return body12 + str((10 - s % 10) % 10)


def season(doy, peak_doy, strength):
    """Smooth yearly curve: 1 + strength * cos(distance to peak)."""
    return 1 + strength * math.cos(2 * math.pi * (doy - peak_doy) / 365.25)


HOLIDAYS = [
    # (month, day, days_before, lift, applies_to)  applies_to: set of tags or None for all
    (3, 21, 10, 1.45, None),            # Navro'z
    (3, 20, 12, 1.35, {"festive"}),      # Ramazon hayiti 2026 (approx.)
    (3, 30, 12, 1.25, {"festive"}),      # Ramazon hayiti 2025 window (approx.)
    (5, 27, 10, 1.35, {"festive"}),      # Qurbon hayiti 2026 (approx.)
    (6, 6, 10, 1.30, {"festive"}),       # Qurbon hayiti 2025 (approx.)
    (9, 1, 14, 1.60, {"school"}),        # 1-sentabr
    (12, 31, 12, 1.30, None),           # Yangi yil
]


def holiday_lift(d, tags):
    lift = 1.0
    for m, day, before, l, applies in HOLIDAYS:
        for year in (d.year, d.year + 1):
            try:
                h = date(year, m, day)
            except ValueError:
                continue
            delta = (h - d).days
            if 0 <= delta <= before and (applies is None or applies & tags):
                lift = max(lift, l)
    return lift


CLOTHING = [
    # name, sku, category, size, color, price, cost, base/day, peak_doy, season_strength, trend/yr, tags
    ("Erkaklar futbolkasi", "SH-TS-M-001", "Erkaklar", "M", "Oq", 89000, 42000, 3.2, 200, 0.55, 0.10, {"summer"}),
    ("Erkaklar jinsi shimi", "SH-JN-M-002", "Erkaklar", "32", "Ko'k", 249000, 135000, 1.6, 300, 0.15, 0.05, {"festive"}),
    ("Erkaklar ko'ylagi", "SH-SH-M-003", "Erkaklar", "L", "Havorang", 179000, 90000, 1.4, 90, 0.20, -0.35, {"festive"}),
    ("Erkaklar xudisi", "SH-HD-M-004", "Erkaklar", "L", "Qora", 229000, 115000, 2.2, 15, 0.75, 0.20, set()),
    ("Ayollar shimi", "SH-TR-W-005", "Ayollar", "S", "Bej", 199000, 98000, 1.5, 280, 0.15, 0.08, {"festive"}),
    ("Ayollar bluzkasi", "SH-BL-W-006", "Ayollar", "M", "Oq", 159000, 76000, 1.8, 120, 0.30, 0.12, {"festive"}),
    ("Ayollar ko'ylagi", "SH-DR-W-007", "Ayollar", "M", "Bordo", 289000, 140000, 1.2, 100, 0.35, 0.15, {"festive"}),
    ("Ayollar kardigani", "SH-CD-W-008", "Ayollar", "M", "Kulrang", 219000, 112000, 1.3, 340, 0.70, 0.05, set()),
    ("Bolalar futbolkasi", "SH-TS-K-009", "Bolalar", "128", "Sariq", 59000, 27000, 2.0, 190, 0.60, 0.10, {"school"}),
    ("Bolalar shimi", "SH-TR-K-010", "Bolalar", "128", "To'q ko'k", 99000, 48000, 1.4, 240, 0.25, 0.05, {"school"}),
    ("Sport kostyumi", "SH-TT-U-011", "Sport", "L", "Qora", 349000, 185000, 0.9, 330, 0.40, 0.70, set()),
    ("Kepka", "SH-CP-U-012", "Aksessuarlar", "Standart", "Qora", 69000, 30000, 1.6, 185, 0.85, -0.05, {"summer"}),
]

GROCERY = [
    # name, sku, category, unit, price, cost, base/day, peak, strength, trend, tags
    ("Non", "OM-BR-001", "Non mahsulotlari", "dona", 4000, 3100, 38, 0, 0.0, 0.05, set()),
    ("Sut 1 l", "OM-MK-002", "Sut mahsulotlari", "litr", 12000, 9600, 14, 120, 0.12, 0.08, set()),
    ("Qatiq 0.5 l", "OM-QT-003", "Sut mahsulotlari", "dona", 8000, 6200, 9, 190, 0.30, 0.04, {"summer"}),
    ("Tuxum 10 dona", "OM-EG-004", "Oziq-ovqat", "quti", 16000, 13200, 7, 20, 0.15, 0.00, {"festive"}),
    ("Shakar 1 kg", "OM-SG-005", "Bakaleya", "kg", 14000, 11800, 5, 75, 0.20, 0.02, {"festive"}),
    ("Un 2 kg", "OM-FL-006", "Bakaleya", "dona", 19000, 15600, 4, 75, 0.25, 0.00, {"festive"}),
    ("Guruch 1 kg", "OM-RC-007", "Bakaleya", "kg", 22000, 17500, 6, 75, 0.20, 0.06, {"festive"}),
    ("Paxta yog'i 1 l", "OM-OL-008", "Bakaleya", "litr", 26000, 21500, 5, 75, 0.20, 0.03, {"festive"}),
    ("Ko'k choy 100 g", "OM-TE-009", "Ichimliklar", "dona", 11000, 7800, 6, 15, 0.15, 0.10, set()),
    ("Suv 1.5 l", "OM-WT-010", "Ichimliklar", "dona", 4000, 2700, 16, 200, 0.70, 0.12, {"summer"}),
    ("Gazli ichimlik 1.5 l", "OM-SD-011", "Ichimliklar", "dona", 13000, 9500, 8, 200, 0.55, -0.10, {"summer"}),
    ("Muzqaymoq", "OM-IC-012", "Shirinliklar", "dona", 6000, 3900, 9, 200, 0.95, 0.15, {"summer"}),
    ("Pechenye", "OM-CK-013", "Shirinliklar", "dona", 9000, 6400, 5, 350, 0.20, 0.35, {"festive"}),
    ("Sovun", "OM-SP-014", "Xo'jalik", "dona", 7000, 4600, 3, 0, 0.0, 0.00, set()),
    ("Kir yuvish kukuni 1 kg", "OM-DT-015", "Xo'jalik", "dona", 32000, 24000, 1.5, 0, 0.0, -0.20, set()),
]

WEEKDAY_CLOTHING = [0.80, 0.85, 0.90, 0.95, 1.10, 1.35, 1.25]  # Mon..Sun: weekend bazaars
WEEKDAY_GROCERY = [0.95, 0.95, 0.97, 1.00, 1.05, 1.08, 1.00]


class Command(BaseCommand):
    help = "Create demo users STYLE HOUSE (clothing) and Oila Market (mini-market) with 16 months of sales"

    def add_arguments(self, parser):
        parser.add_argument("--part", choices=["all", "style", "market", "extras"], default="all",
                            help="Seed in steps (useful on serverless): style, market, then extras")

    def handle(self, *args, **opts):
        part = opts.get("part", "all")
        rng = np.random.default_rng(2026 if part != "market" else 2027)
        random.seed(2026)
        if part in ("all", "style"):
            with transaction.atomic():
                User.objects.filter(username="stylehouse").delete()
                style = self.make_business("stylehouse", "STYLE HOUSE", "clothing", "Urganch", "+998 91 000 11 22",
                                           "Toxirjon", "Atabayev")
            self.stdout.write("Generating STYLE HOUSE sales ...")
            self.generate(style, CLOTHING, WEEKDAY_CLOTHING, rng, clothing=True)
            self.expenses(style, [("rent", 6_000_000), ("salary", 9_000_000), ("utilities", 900_000),
                                  ("tax", 2_400_000)])
        if part in ("all", "market"):
            with transaction.atomic():
                User.objects.filter(username="oilamarket").delete()
                market = self.make_business("oilamarket", "Oila Market", "grocery", "Urganch", "+998 93 000 33 44",
                                            "Dilnoza", "Yusupova")
            self.stdout.write("Generating Oila Market sales ...")
            self.generate(market, GROCERY, WEEKDAY_GROCERY, rng, clothing=False)
            self.expenses(market, [("rent", 3_000_000), ("salary", 4_500_000), ("utilities", 1_100_000),
                                   ("tax", 900_000)])
        if part in ("all", "extras"):
            style = Business.objects.filter(owner__username="stylehouse").first()
            market = Business.objects.filter(owner__username="oilamarket").first()
            if not (style and market):
                self.stdout.write(self.style.ERROR("Seed style and market first"))
                return
            with transaction.atomic():
                # demo partner shops (and their listings, deals and profiles) go first, then everything is rebuilt
                for b in Business.objects.filter(owner__username__startswith="demo-partner-"):
                    u = b.owner
                    b.delete()
                    u.delete()
                PartnerProfile.objects.filter(is_demo=True).delete()
                PartnerProfile.objects.filter(business__in=[style, market]).delete()
                Benchmark.objects.filter(is_synthetic=True).delete()
                self.benchmarks(rng)
                self.partners(style, market)
                from core.services.demo_market import seed as seed_market
                seed_market()
        self.stdout.write(self.style.SUCCESS(
            f"Done ({part}). Log in as stylehouse / {DEMO_PASSWORD}  or  oilamarket / {DEMO_PASSWORD}"))

    # ------------------------------------------------------------------
    def make_business(self, username, name, btype, city, phone, first, last):
        u = User.objects.create_user(username=username, password=DEMO_PASSWORD, first_name=first, last_name=last)
        return Business.objects.create(owner=u, name=name, business_type=btype, region="khorezm", city=city,
                                       phone=phone, lead_time_days=7 if btype == "clothing" else 2,
                                       order_cycle_days=30 if btype == "clothing" else 7)

    def generate(self, business, spec, weekday, rng, clothing):
        today = timezone.localdate()
        start = today - timedelta(days=HISTORY_DAYS)
        now = timezone.localtime()
        today_fraction = max(0.3, min(1.0, (now.hour - 8) / 12)) if now.hour >= 8 else 0.3
        products = []
        for i, row in enumerate(spec):
            if clothing:
                name, sku, cat, size, color, price, cost, base, peak, strength, trend, tags = row
                unit = "dona"
            else:
                name, sku, cat, unit, price, cost, base, peak, strength, trend, tags = row
                base *= 1.6
                size = color = ""
            p = Product.objects.create(
                business=business, name=name, sku=sku, category=cat, size=size, color=color, unit=unit,
                barcode=ean13(f"478{'1' if clothing else '2'}{i + 1:08d}"),
                selling_price=Decimal(price), purchase_cost=Decimal(cost), stock_quantity=0,
                min_stock=max(3, int(base * 4)))
            products.append((p, base, peak, strength, trend, tags))

        lead = business.lead_time_days
        sales, stockouts, moves = [], [], []
        receipt_counter = [0]
        state = {}
        for p, base, *_ in products:
            state[p.id] = {"stock": int(base * 40), "incoming": [], "promo_until": None, "promo_pct": 0}
            moves.append(InventoryMovement(business=business, product=p, kind="in", quantity=int(base * 40),
                                           note="Boshlang'ich qoldiq", date=start))

        d = start
        while d <= today:
            doy = d.timetuple().tm_yday
            years_from_now = (d - today).days / 365.25
            day_lines = []
            for p, base, peak, strength, trend, tags in products:
                st = state[p.id]
                # deliveries arriving today
                for arr in [x for x in st["incoming"] if x[0] <= d]:
                    st["stock"] += arr[1]
                    moves.append(InventoryMovement(business=business, product=p, kind="in", quantity=arr[1],
                                                   note="Yetkazib beruvchidan kirim", date=d))
                st["incoming"] = [x for x in st["incoming"] if x[0] > d]
                # promotions: a few per year, 4-7 days, 10-25% off
                if st["promo_until"] and d > st["promo_until"]:
                    st["promo_until"], st["promo_pct"] = None, 0
                if st["promo_until"] is None and rng.random() < (0.012 if clothing else 0.006):
                    st["promo_until"] = d + timedelta(days=int(rng.integers(4, 8)))
                    st["promo_pct"] = int(rng.choice([10, 15, 20, 25] if clothing else [5, 10]))
                lam = (base * season(doy, peak, strength) * weekday[d.weekday()] * holiday_lift(d, tags)
                       * math.exp(trend * years_from_now))
                if st["promo_pct"]:
                    lam *= 1 + st["promo_pct"] / 40
                if d == today:
                    lam *= today_fraction
                demand = int(rng.poisson(max(lam, 0.01)))
                sold = min(demand, st["stock"])
                st["stock"] -= sold
                if st["stock"] == 0 and demand > 0:
                    stockouts.append(StockoutDay(product=p, date=d))
                if sold:
                    day_lines.append((p, sold, st["promo_pct"]))
                # reorder policy: when stock + pipeline below reorder point, order ~3-5 weeks of base demand.
                pipeline = sum(x[1] for x in st["incoming"])
                expected = base * season(doy, peak, strength) * math.exp(trend * years_from_now)
                rop = expected * (lead + 4)
                if st["stock"] + pipeline < rop and d < today - timedelta(days=lead):
                    qty = int(expected * rng.uniform(21, 35)) + 1
                    delay = lead + int(rng.choice([0, 0, 0, 1, 2, 5]))  # suppliers are sometimes late
                    st["incoming"].append((d + timedelta(days=delay), qty))
            sales.extend(self.to_receipts(business, d, day_lines, receipt_counter, clothing))
            d += timedelta(days=1)

        for s in sales:
            s.compute_totals()
        Sale.objects.bulk_create(sales, batch_size=2000)
        StockoutDay.objects.bulk_create(stockouts, batch_size=2000, ignore_conflicts=True)
        InventoryMovement.objects.bulk_create(moves, batch_size=2000)
        for p, *_ in products:
            p.stock_quantity = state[p.id]["stock"]
            p.save(update_fields=["stock_quantity"])
        self.shape_final_state(business, clothing)
        self.stdout.write(f"  {len(sales)} sale lines, {len(stockouts)} stockout days")

    def to_receipts(self, business, d, lines, counter, clothing):
        """Split a day's units into customer receipts of 1-3 (clothing) or 2-6 (grocery) items."""
        units = []
        for p, q, promo in lines:
            units.extend([(p, promo)] * q)
        random.shuffle(units)
        out = []
        i = 0
        while i < len(units):
            size = random.choice([1, 1, 1, 2, 2, 3]) if clothing else random.choice([1, 2, 2, 3, 3, 4, 5, 6])
            chunk = units[i:i + size]
            i += size
            counter[0] += 1
            ref = f"{'SH' if clothing else 'OM'}-{d.strftime('%y%m%d')}-{counter[0]:06d}"
            merged = {}
            for p, promo in chunk:
                key = p.id
                if key not in merged:
                    merged[key] = [p, 0, promo]
                merged[key][1] += 1
            for p, q, promo in merged.values():
                out.append(Sale(business=business, product=p, date=d, order_ref=ref, quantity=q,
                                unit_price=p.selling_price, unit_cost=p.purchase_cost,
                                discount_pct=Decimal(promo), source="demo"))
        return out

    def shape_final_state(self, business, clothing):
        """Make sure the demo shows each kind of recommendation with a coherent story."""
        today = timezone.localdate()
        adjust = {}
        if clothing:
            adjust = {"SH-HD-M-004": 9,    # winter hoodie, selling fast, almost out -> urgent reorder
                      "SH-TT-U-011": 6,    # tracksuit growing fast, low stock
                      "SH-CP-U-012": 140,  # caps in December -> overstock / slow
                      "SH-SH-M-003": 85}   # declining shirts with lots of stock
        else:
            adjust = {"OM-BR-001": 30, "OM-TE-009": 8, "OM-IC-012": 260, "OM-DT-015": 60}
        for sku, qty in adjust.items():
            p = Product.objects.get(business=business, sku=sku)
            diff = qty - p.stock_quantity
            p.stock_quantity = qty
            p.save(update_fields=["stock_quantity"])
            InventoryMovement.objects.create(business=business, product=p, kind="adjust", quantity=diff,
                                             note="Inventarizatsiya", date=today)

    def expenses(self, business, items):
        today = timezone.localdate()
        d = (today - timedelta(days=HISTORY_DAYS)).replace(day=1)
        rows = []
        while d <= today:
            for cat, amount in items:
                jitter = 1 + random.uniform(-0.05, 0.05) if cat == "utilities" else 1
                rows.append(Expense(business=business, date=d + timedelta(days=4), category=cat,
                                    amount=Decimal(int(amount * jitter))))
            d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
        Expense.objects.bulk_create([r for r in rows if r.date <= today])

    def benchmarks(self, rng):
        params = {  # growth mean, sd; margin mean, sd; aov mean, sd; turnover mean, sd; peers in Khorezm
            "clothing": (5, 12, 46, 7, 260_000, 75_000, 10, 4, 23),
            "grocery": (3, 8, 20, 4, 40_000, 11_000, 24, 8, 31),
            "cosmetics": (4, 10, 38, 8, 120_000, 40_000, 4.5, 1.5, 14),
            "electronics": (1, 12, 22, 6, 900_000, 300_000, 5, 1.8, 11),
            "pharmacy": (3, 7, 24, 5, 70_000, 20_000, 7, 2, 18),
            "household": (2, 9, 30, 7, 85_000, 30_000, 5, 1.7, 12),
            "other": (2, 10, 30, 8, 100_000, 40_000, 5, 2, 9),
        }
        rows = []
        for btype, (gm, gs, mm, ms, am, asd, tm, ts, n) in params.items():
            for region, count in (("khorezm", n), ("tashkent", n * 3)):
                for i in range(count):
                    rows.append(Benchmark(
                        business_type=btype, region=region, peer_code=f"{btype[:3]}-{region[:3]}-{i:03d}",
                        sales_growth=float(rng.normal(gm, gs)), gross_margin=float(np.clip(rng.normal(mm, ms), 3, 80)),
                        avg_order_value=float(max(5000, rng.normal(am, asd))),
                        inventory_turnover=float(max(0.5, rng.normal(tm, ts))), is_synthetic=True))
        Benchmark.objects.bulk_create(rows)

    def partners(self, style, market):
        sp = PartnerProfile.objects.create(
            business=style, display_name=style.name, business_type="clothing", region="khorezm", role="retailer",
            offers="futbolka, jinsi, ko'ylak, xudi, sport kostyumi, kepka, bolalar kiyimi",
            needs="futbolka, xudi, sport kostyumi, jinsi, ayollar ko'ylagi, kardigan, kepka",
            preference="supplier", contact_name="Toxirjon Atabayev", contact_phone=style.phone)
        mp = PartnerProfile.objects.create(
            business=market, display_name=market.name, business_type="grocery", region="khorezm", role="retailer",
            offers="non, sut, choy, shakar, un, suv, muzqaymoq",
            needs="sut, qatiq, non, shakar, un, guruch, yog', choy, muzqaymoq, suv",
            preference="supplier", contact_name="Dilnoza Yusupova", contact_phone=market.phone)
        demo = [
            ("Urganch Tekstil", "clothing", "khorezm", "manufacturer", "futbolka, xudi, sport kostyumi, bolalar kiyimi, mato",
             "", "+998 62 224 10 10", "Sardor Matyoqubov"),
            ("Xiva Denim Ulgurji", "clothing", "khorezm", "wholesaler", "jinsi, ayollar shimi, bolalar kiyimi",
             "", "+998 62 375 20 20", "Bekzod Rahimov"),
            ("Toshkent Moda Ulgurji", "clothing", "tashkent", "wholesaler",
             "ayollar ko'ylagi, kardigan, bluzka, ko'ylak", "", "+998 71 200 30 30", "Malika Karimova"),
            ("Kepka Fabrikasi", "clothing", "fergana", "manufacturer", "kepka, sport kostyumi", "",
             "+998 73 244 40 40", "Jasur Tursunov"),
            ("Bog'ot Bozor Kiyim", "clothing", "khorezm", "retailer", "", "futbolka, kepka, bolalar kiyimi",
             "+998 97 111 50 50", "Anvar Qurbonov"),
            ("Xorazm Sut", "grocery", "khorezm", "manufacturer", "sut, qatiq, sariyog', tvorog", "",
             "+998 62 226 60 60", "Ulug'bek Sobirov"),
            ("Urganch Non Zavodi", "grocery", "khorezm", "manufacturer", "non, pechenye", "", "+998 62 227 70 70",
             "Rustam Ollayorov"),
            ("Gurlan Ulgurji Oziq-ovqat", "grocery", "khorezm", "wholesaler", "shakar, un, guruch, yog', choy",
             "", "+998 62 552 80 80", "Feruza Jumaniyozova"),
            ("Muz Tayyor", "grocery", "khorezm", "manufacturer", "muzqaymoq", "", "+998 91 433 90 90",
             "Otabek Saidov"),
            ("Xiva Mehmonxona Servis", "other", "khorezm", "retailer", "", "non, choy, suv, shakar",
             "+998 62 375 00 01", "Nodira Ismoilova"),
        ]
        profiles = {}
        for name, bt, region, role, offers, needs, phone, contact in demo:
            profiles[name] = PartnerProfile.objects.create(
                display_name=name, business_type=bt, region=region, role=role, offers=offers, needs=needs,
                preference="buyer" if role != "retailer" else "supplier", contact_phone=phone, contact_name=contact,
                is_demo=True)
        PartnershipRequest.objects.create(from_profile=profiles["Urganch Tekstil"], to_profile=sp,
                                          message="Qishki xudi va sport kostyumlari bo'yicha ulgurji narx taklif qilamiz")
        PartnershipRequest.objects.create(from_profile=profiles["Xorazm Sut"], to_profile=mp, status="accepted",
                                          message="Har kuni ertalab yetkazib beramiz")
