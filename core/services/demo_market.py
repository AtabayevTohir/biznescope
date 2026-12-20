"""Demo market: every demo partner profile gets its own (login-less) shop and listings, so offers, counter-offers
and deals can be shown end to end. Works with a migration's historical models (pass `apps`) or the live ones.
Idempotent: profiles that already have a shop are skipped."""
from decimal import Decimal

# Wholesale price per unit, so'm (demo figures, not market data)
PRICES = {
    "futbolka": 45000, "xudi": 120000, "sport kostyumi": 180000, "bolalar kiyimi": 50000, "mato": 30000,
    "jinsi": 110000, "ayollar shimi": 95000, "ayollar ko'ylagi": 130000, "kardigan": 140000, "bluzka": 85000,
    "ko'ylak": 90000, "kepka": 30000, "sut": 9000, "qatiq": 7000, "sariyog'": 25000, "tvorog": 18000, "non": 3000,
    "pechenye": 22000, "shakar": 12500, "un": 14000, "guruch": 17000, "yog'": 19500, "choy": 9500,
    "muzqaymoq": 4500, "suv": 3500,
}
UNITS = {"mato": "metr", "shakar": "kg", "un": "kg", "guruch": "kg", "yog'": "litr", "sut": "litr"}


def seed(apps=None):
    if apps is None:
        from django.apps import apps as live
        apps = live
    User = apps.get_model("auth", "User")
    Business = apps.get_model("core", "Business")
    PartnerProfile = apps.get_model("core", "PartnerProfile")
    Listing = apps.get_model("core", "Listing")
    made = 0
    for prof in PartnerProfile.objects.filter(is_demo=True, business__isnull=True):
        username = f"demo-partner-{prof.pk}"
        user, _ = User.objects.get_or_create(username=username, defaults={"is_active": False, "password": "!"})
        if Business.objects.filter(owner=user).exists():
            b = Business.objects.get(owner=user)
        else:
            b = Business.objects.create(owner=user, name=prof.display_name, business_type=prof.business_type,
                                        region=prof.region, lead_time_days=2, share_benchmark=False)
        prof.business = b
        prof.save(update_fields=["business"])
        big = prof.role in ("wholesaler", "manufacturer")
        days = 1 if prof.region == "khorezm" else 4
        for tag in [t.strip().lower() for t in (prof.offers or "").split(",") if t.strip()]:
            price = PRICES.get(tag)
            if not price:
                continue
            # manufacturers sell a little cheaper than wholesalers
            p = Decimal(price) * (Decimal("0.95") if prof.role == "manufacturer" else 1)
            Listing.objects.create(business=b, kind="sell", title=tag.capitalize(), category=prof.business_type,
                                   quantity=1000 if big else 80, unit=UNITS.get(tag, "dona"), price=p.quantize(Decimal("1")),
                                   min_order=20 if big else 5, delivery_days=days,
                                   note="Ulgurji narx. Katta hajmga chegirma bor" if big else "")
        for tag in [t.strip().lower() for t in (prof.needs or "").split(",") if t.strip()]:
            price = PRICES.get(tag)
            if not price:
                continue
            Listing.objects.create(business=b, kind="buy", title=tag.capitalize(), category=prof.business_type,
                                   quantity=60 if prof.role == "retailer" else 200, unit=UNITS.get(tag, "dona"),
                                   price=(Decimal(price) * Decimal("0.9")).quantize(Decimal("1")), min_order=1,
                                   delivery_days=3, note="Doimiy xaridor, har oy olamiz")
        made += 1
    return made
