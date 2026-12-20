from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class Timestamped(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Business(Timestamped):
    TYPE_CHOICES = [
        ("clothing", "Kiyim-kechak"),
        ("grocery", "Oziq-ovqat / mini-market"),
        ("cosmetics", "Kosmetika"),
        ("electronics", "Elektronika"),
        ("pharmacy", "Dorixona"),
        ("household", "Xo'jalik mollari"),
        ("other", "Boshqa"),
    ]
    REGION_CHOICES = [
        ("khorezm", "Xorazm"), ("tashkent", "Toshkent"), ("samarkand", "Samarqand"),
        ("bukhara", "Buxoro"), ("fergana", "Farg'ona"), ("andijan", "Andijon"),
        ("namangan", "Namangan"), ("karakalpakstan", "Qoraqalpog'iston"),
        ("kashkadarya", "Qashqadaryo"), ("surkhandarya", "Surxondaryo"),
        ("navoi", "Navoiy"), ("jizzakh", "Jizzax"), ("syrdarya", "Sirdaryo"),
    ]
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="business")
    name = models.CharField("Nomi", max_length=120)
    business_type = models.CharField("Faoliyat turi", max_length=20, choices=TYPE_CHOICES, default="other")
    region = models.CharField("Hudud", max_length=20, choices=REGION_CHOICES, default="khorezm")
    city = models.CharField("Shahar", max_length=80, blank=True)
    phone = models.CharField("Telefon", max_length=32, blank=True)
    lead_time_days = models.PositiveSmallIntegerField(
        "Yetkazib berish muddati (kun)", default=7, validators=[MinValueValidator(1), MaxValueValidator(90)],
        help_text="Buyurtma berilgandan mol kelguncha o'rtacha necha kun o'tadi")
    order_cycle_days = models.PositiveSmallIntegerField(
        "Buyurtma oralig'i (kun)", default=30, validators=[MinValueValidator(1), MaxValueValidator(120)],
        help_text="Odatda necha kunda bir marta mol buyurtma qilasiz. Tavsiya etilgan miqdor shu davrga yetadi")
    plan = models.CharField(max_length=10, default="pro")
    share_benchmark = models.BooleanField("Anonim reytingda ishtirok etish", default=True)

    def __str__(self):
        return self.name

    @property
    def has_size_color(self):
        return self.business_type == "clothing"


class Product(Timestamped):
    UNIT_CHOICES = [("dona", "dona"), ("kg", "kg"), ("litr", "litr"), ("quti", "quti"), ("juft", "juft")]
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="products")
    name = models.CharField("Nomi", max_length=160)
    sku = models.CharField("SKU", max_length=64)
    barcode = models.CharField("Barkod", max_length=64, blank=True, db_index=True)
    external_ref = models.CharField(max_length=120, blank=True, db_index=True,
                                    help_text="ID in a connected system, e.g. moysklad:<uuid>")
    category = models.CharField("Kategoriya", max_length=80)
    size = models.CharField("O'lcham", max_length=40, blank=True)
    color = models.CharField("Rang", max_length=40, blank=True)
    unit = models.CharField("Birlik", max_length=8, choices=UNIT_CHOICES, default="dona")
    selling_price = models.DecimalField("Sotish narxi", max_digits=14, decimal_places=2,
                                        validators=[MinValueValidator(Decimal("0.01"))])
    purchase_cost = models.DecimalField("Tannarx", max_digits=14, decimal_places=2,
                                        validators=[MinValueValidator(Decimal("0"))])
    stock_quantity = models.IntegerField("Ombordagi qoldiq", default=0, validators=[MinValueValidator(0)])
    min_stock = models.PositiveIntegerField("Minimal qoldiq", default=5)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["business", "sku"], name="uniq_sku_per_business"),
        ]

    def __str__(self):
        return f"{self.name} ({self.sku})"

    @property
    def margin_pct(self):
        if not self.selling_price:
            return 0
        return float((self.selling_price - self.purchase_cost) / self.selling_price * 100)

    @property
    def stock_value(self):
        return self.stock_quantity * self.purchase_cost


class Sale(Timestamped):
    """One line of a receipt. Lines sharing order_ref belong to one customer order."""
    SOURCE_CHOICES = [("manual", "Qo'lda"), ("scan", "Skaner"), ("csv", "CSV import"), ("photo", "Daftar rasmi"),
                      ("demo", "Demo"), ("moysklad", "MoySklad"), ("billz", "BILLZ"), ("onec", "1C")]
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="sales")
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="sales")
    date = models.DateField("Sana", db_index=True)
    order_ref = models.CharField(max_length=40, blank=True, db_index=True)
    quantity = models.PositiveIntegerField("Miqdor", validators=[MinValueValidator(1)])
    unit_price = models.DecimalField("Sotish narxi", max_digits=14, decimal_places=2)
    unit_cost = models.DecimalField("Tannarx", max_digits=14, decimal_places=2)
    discount_pct = models.DecimalField("Chegirma %", max_digits=5, decimal_places=2, default=0,
                                       validators=[MinValueValidator(0), MaxValueValidator(100)])
    total_revenue = models.DecimalField(max_digits=16, decimal_places=2)
    total_cost = models.DecimalField(max_digits=16, decimal_places=2)
    source = models.CharField(max_length=10, choices=SOURCE_CHOICES, default="manual")

    class Meta:
        ordering = ["-date", "-id"]
        indexes = [models.Index(fields=["business", "date"]), models.Index(fields=["product", "date"])]

    def compute_totals(self):
        gross = Decimal(self.quantity) * Decimal(self.unit_price)
        self.total_revenue = (gross * (Decimal(100) - Decimal(self.discount_pct)) / Decimal(100)).quantize(Decimal("0.01"))
        self.total_cost = (Decimal(self.quantity) * Decimal(self.unit_cost)).quantize(Decimal("0.01"))

    def save(self, *args, **kwargs):
        self.compute_totals()
        super().save(*args, **kwargs)

    @property
    def gross_profit(self):
        return self.total_revenue - self.total_cost


class InventoryMovement(Timestamped):
    KIND_CHOICES = [("in", "Kirim"), ("out", "Sotuv"), ("adjust", "Tuzatish"), ("return", "Qaytarish")]
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="movements")
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="movements")
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    quantity = models.IntegerField()  # signed: + adds stock, - removes stock
    note = models.CharField(max_length=200, blank=True)
    date = models.DateField()

    class Meta:
        ordering = ["-date", "-id"]


class StockoutDay(models.Model):
    """A day the product had zero stock. Zero sales on these days are not true zero demand,
    so the forecasting engine excludes them from training."""
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="stockouts")
    date = models.DateField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["product", "date"], name="uniq_stockout")]


class Expense(Timestamped):
    CATEGORY_CHOICES = [("rent", "Ijara"), ("salary", "Ish haqi"), ("utilities", "Kommunal"),
                        ("marketing", "Marketing"), ("tax", "Soliq"), ("other", "Boshqa")]
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="expenses")
    date = models.DateField("Sana")
    category = models.CharField("Turi", max_length=20, choices=CATEGORY_CHOICES)
    amount = models.DecimalField("Summa", max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    note = models.CharField("Izoh", max_length=200, blank=True)

    class Meta:
        ordering = ["-date"]


class Forecast(Timestamped):
    """Cached result of the forecasting engine for one product."""
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="forecasts")
    product = models.OneToOneField(Product, on_delete=models.CASCADE, related_name="forecast")
    horizon_days = models.PositiveSmallIntegerField(default=30)
    method = models.CharField(max_length=40)
    qty = models.FloatField()
    qty_low = models.FloatField()
    qty_high = models.FloatField()
    daily = models.JSONField(default=list)
    mae = models.FloatField(null=True)
    wmape = models.FloatField(null=True)
    methods_compared = models.JSONField(default=dict)
    confidence = models.CharField(max_length=10)  # high / medium / low / none
    history_days = models.PositiveIntegerField(default=0)
    trend_pct = models.FloatField(default=0)
    note = models.CharField(max_length=240, blank=True)


class Recommendation(Timestamped):
    KIND_CHOICES = [("reorder", "Buyurtma"), ("low_stock", "Kam qoldiq"), ("growing", "O'sish"),
                    ("declining", "Pasayish"), ("dead_stock", "Harakatsiz mol"), ("overstock", "Ortiqcha zaxira"),
                    ("low_margin", "Past marja"), ("lost_sales", "Yo'qotilgan savdo")]
    PRIORITY_CHOICES = [(1, "Yuqori"), (2, "O'rta"), (3, "Past")]
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="recommendations")
    product = models.ForeignKey(Product, on_delete=models.CASCADE, null=True, blank=True)
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    priority = models.PositiveSmallIntegerField(choices=PRIORITY_CHOICES, default=2)
    title = models.CharField(max_length=200)
    detail = models.TextField()
    action = models.CharField(max_length=200, blank=True)
    impact = models.DecimalField(max_digits=16, decimal_places=0, default=0)  # so'm at stake
    metrics = models.JSONField(default=dict)
    is_done = models.BooleanField(default=False)

    class Meta:
        ordering = ["is_done", "priority", "-impact"]


class Benchmark(models.Model):
    """Aggregated, anonymised metrics of a peer business. In the hackathon build these are
    synthetic and flagged is_synthetic=True. Individual peers are never shown, only percentiles."""
    business_type = models.CharField(max_length=20)
    region = models.CharField(max_length=20)
    peer_code = models.CharField(max_length=20)
    sales_growth = models.FloatField()
    gross_margin = models.FloatField()
    avg_order_value = models.FloatField()
    inventory_turnover = models.FloatField()
    is_synthetic = models.BooleanField(default=True)


class PartnerProfile(Timestamped):
    PREF_CHOICES = [("supplier", "Yetkazib beruvchi qidiraman"), ("buyer", "Xaridor qidiraman"),
                    ("both", "Ikkalasi ham")]
    ROLE_CHOICES = [("retailer", "Chakana do'kon"), ("wholesaler", "Ulgurji"), ("manufacturer", "Ishlab chiqaruvchi")]
    business = models.OneToOneField(Business, on_delete=models.CASCADE, null=True, blank=True, related_name="partner_profile")
    display_name = models.CharField(max_length=120)
    business_type = models.CharField(max_length=20)
    region = models.CharField(max_length=20)
    role = models.CharField("Rol", max_length=20, choices=ROLE_CHOICES, default="retailer")
    offers = models.CharField("Taklif qiladigan mahsulotlar", max_length=400, blank=True,
                              help_text="Vergul bilan ajrating: futbolka, jinsi, mato")
    needs = models.CharField("Kerakli mahsulotlar", max_length=400, blank=True,
                             help_text="Vergul bilan ajrating")
    preference = models.CharField("Hamkorlik turi", max_length=10, choices=PREF_CHOICES, default="both")
    contact_phone = models.CharField(max_length=32, blank=True)
    contact_name = models.CharField(max_length=80, blank=True)
    is_demo = models.BooleanField(default=False)

    def __str__(self):
        return self.display_name

    @staticmethod
    def tags(text):
        return {t.strip().lower() for t in (text or "").split(",") if t.strip()}


class PartnershipRequest(Timestamped):
    STATUS_CHOICES = [("pending", "Kutilmoqda"), ("accepted", "Qabul qilindi"), ("declined", "Rad etildi")]
    from_profile = models.ForeignKey(PartnerProfile, on_delete=models.CASCADE, related_name="sent")
    to_profile = models.ForeignKey(PartnerProfile, on_delete=models.CASCADE, related_name="received")
    message = models.CharField(max_length=300, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="pending")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["from_profile", "to_profile"], name="uniq_request")]


class LoginAttempt(models.Model):
    """Failed sign-ins, used to lock out brute-force attempts per username and per IP."""
    username = models.CharField(max_length=150, db_index=True)
    ip = models.CharField(max_length=64, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)


class ChatMessage(models.Model):
    """One turn of the shop assistant conversation. `cards` holds structured evidence the UI renders."""
    ROLE_CHOICES = [("user", "Foydalanuvchi"), ("assistant", "Yordamchi")]
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="chat_messages")
    role = models.CharField(max_length=10, choices=ROLE_CHOICES)
    content = models.TextField()
    cards = models.JSONField(default=list, blank=True)
    tools_used = models.JSONField(default=list, blank=True)
    provider = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["created_at", "id"]


class PurchaseOrder(Timestamped):
    STATUS_CHOICES = [("draft", "Qoralama"), ("approved", "Tasdiqlangan"), ("sent", "Yuborilgan"),
                      ("received", "Qabul qilingan"), ("cancelled", "Bekor qilingan")]
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="purchase_orders")
    supplier = models.ForeignKey(PartnerProfile, on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name="purchase_orders")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="draft")
    note = models.CharField("Izoh", max_length=300, blank=True)
    created_by_agent = models.BooleanField(default=False)
    approved_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    received_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def number(self):
        return f"PO-{self.pk:05d}"

    @property
    def total_cost(self):
        return sum((l.quantity * l.unit_cost for l in self.lines.all()), Decimal(0))

    @property
    def total_units(self):
        return sum(l.quantity for l in self.lines.all())


class PurchaseOrderLine(models.Model):
    order = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey(Product, on_delete=models.CASCADE)
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1), MaxValueValidator(1_000_000)])
    unit_cost = models.DecimalField(max_digits=14, decimal_places=2)
    reason = models.CharField(max_length=200, blank=True)

    @property
    def line_total(self):
        return self.quantity * self.unit_cost


# ---------------------------------------------------------------- B2B market (Bozor)

class Listing(Timestamped):
    """A public offer to sell, or a public request to buy, published by its owner (never by the AI on its own)."""
    KIND_CHOICES = [("sell", "Sotaman"), ("buy", "Sotib olaman")]
    STATUS_CHOICES = [("active", "Faol"), ("paused", "To'xtatilgan"), ("closed", "Yopilgan")]
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="listings")
    kind = models.CharField("Turi", max_length=4, choices=KIND_CHOICES, default="sell")
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True, related_name="listings",
                                verbose_name="Ombordagi mahsulot")
    title = models.CharField("Nomi", max_length=160)
    category = models.CharField("Kategoriya", max_length=80, blank=True)
    quantity = models.PositiveIntegerField("Miqdor", validators=[MinValueValidator(1)])
    unit = models.CharField("Birlik", max_length=8, default="dona")
    price = models.DecimalField("Narx (1 birlik, so'm)", max_digits=14, decimal_places=2,
                                validators=[MinValueValidator(0)])
    min_order = models.PositiveIntegerField("Minimal buyurtma", default=1, validators=[MinValueValidator(1)])
    delivery_days = models.PositiveSmallIntegerField("Yetkazish (kun)", default=2,
                                                     validators=[MinValueValidator(0), MaxValueValidator(60)])
    note = models.CharField("Izoh", max_length=300, blank=True)
    status = models.CharField(max_length=8, choices=STATUS_CHOICES, default="active")

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.get_kind_display()}: {self.title}"


class Deal(Timestamped):
    """A negotiation and then a trade between two businesses. The side that did NOT set the current terms
    answers (accept / reject / counter). After agreement the seller ships and the buyer confirms receipt."""
    STATUS_CHOICES = [("offer", "Muzokara"), ("accepted", "Kelishildi"), ("shipped", "Jo'natildi"),
                      ("completed", "Yakunlandi"), ("rejected", "Rad etildi"), ("cancelled", "Bekor qilindi")]
    OPEN = ("offer", "accepted", "shipped")
    listing = models.ForeignKey(Listing, on_delete=models.SET_NULL, null=True, blank=True, related_name="deals")
    buyer = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="deals_bought")
    seller = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="deals_sold")
    title = models.CharField(max_length=160)
    unit = models.CharField(max_length=8, default="dona")
    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=14, decimal_places=2)
    delivery_days = models.PositiveSmallIntegerField(default=2)
    terms_by = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="+")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="offer")
    seller_product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    buyer_product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    commission_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    buyer_seen_at = models.DateTimeField(null=True, blank=True)
    seller_seen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-updated_at", "-id"]

    @property
    def number(self):
        return f"B-{self.pk:05d}"

    @property
    def total(self):
        return self.quantity * self.unit_price

    def other(self, business):
        return self.seller if business.pk == self.buyer_id else self.buyer

    def role(self, business):
        return "buyer" if business.pk == self.buyer_id else "seller" if business.pk == self.seller_id else None


class DealEvent(Timestamped):
    """Everything that happened in a deal, in order: offers, counter-offers, decisions and chat messages."""
    ACTION_CHOICES = [("offer", "Taklif"), ("counter", "Qarshi taklif"), ("accept", "Qabul qildi"),
                      ("reject", "Rad etdi"), ("cancel", "Bekor qildi"), ("ship", "Jo'natdi"),
                      ("receive", "Qabul qilib oldi"), ("message", "Xabar")]
    deal = models.ForeignKey(Deal, on_delete=models.CASCADE, related_name="events")
    actor = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="+")
    action = models.CharField(max_length=10, choices=ACTION_CHOICES)
    quantity = models.PositiveIntegerField(null=True, blank=True)
    unit_price = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    delivery_days = models.PositiveSmallIntegerField(null=True, blank=True)
    text = models.CharField(max_length=1000, blank=True)

    class Meta:
        ordering = ["created_at", "id"]


class Integration(Timestamped):
    """A connection to an outside accounting / POS system. The token is stored encrypted and never shown again."""
    PROVIDER_CHOICES = [("moysklad", "MoySklad"), ("billz", "BILLZ"), ("onec", "1C")]
    STATUS_CHOICES = [("connected", "Ulangan"), ("error", "Xato"), ("off", "O'chirilgan")]
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="integrations")
    provider = models.CharField(max_length=10, choices=PROVIDER_CHOICES)
    token_enc = models.TextField(blank=True)
    token_hint = models.CharField(max_length=12, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="connected")
    last_sync_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)
    last_result = models.JSONField(default=dict, blank=True)
    options = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["business", "provider"], name="uniq_integration_per_provider")]
