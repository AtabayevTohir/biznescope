from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User

from .models import Business, Expense, Listing, PartnerProfile, Product, Sale


class StyledMixin:
    def _style(self):
        for name, f in self.fields.items():
            w = f.widget
            if isinstance(w, forms.CheckboxInput):
                w.attrs.setdefault("class", "check")
            elif isinstance(w, forms.Select):
                w.attrs.setdefault("class", "input select")
            else:
                w.attrs.setdefault("class", "input")


class RegisterForm(StyledMixin, UserCreationForm):
    business_name = forms.CharField(label="Do'kon nomi", max_length=120)
    business_type = forms.ChoiceField(label="Faoliyat turi", choices=Business.TYPE_CHOICES)
    region = forms.ChoiceField(label="Hudud", choices=Business.REGION_CHOICES)
    first_name = forms.CharField(label="Ismingiz", max_length=60)

    class Meta:
        model = User
        fields = ("username", "first_name")
        labels = {"username": "Login"}

    def clean_username(self):
        from django.conf import settings
        name = self.cleaned_data["username"]
        reserved = set(settings.DEMO_USERNAMES) | {"admin", "root", "administrator", "support", "biznescope"}
        if name.lower() in reserved or name.lower().startswith("demo-partner-"):
            raise forms.ValidationError("Bu login band. Boshqasini tanlang")
        return name

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["password1"].label = "Parol"
        self.fields["password2"].label = "Parolni takrorlang"
        for f in ("username", "password1", "password2"):
            self.fields[f].help_text = ""
        self.order_fields(["business_name", "business_type", "region", "first_name", "username", "password1",
                           "password2"])
        self._style()


class ProductForm(StyledMixin, forms.ModelForm):
    class Meta:
        model = Product
        fields = ["name", "sku", "barcode", "category", "size", "color", "unit", "selling_price", "purchase_cost",
                  "stock_quantity", "min_stock"]

    def __init__(self, *a, business=None, **kw):
        super().__init__(*a, **kw)
        self.business = business
        self.fields["sku"].required = False
        self.fields["sku"].help_text = "Bo'sh qoldiring — tizim o'zi yaratadi (masalan ERK-0013)"
        self.fields["barcode"].help_text = "Qadoqdagi shtrix-kod. Yo'q bo'lsa bo'sh qoldiring"
        self.fields["barcode"].widget.attrs["inputmode"] = "numeric"
        self.fields["barcode"].widget.attrs["data-scan-target"] = "1"
        if business and not business.has_size_color:
            self.fields["size"].widget = forms.HiddenInput()
            self.fields["color"].widget = forms.HiddenInput()
        cats = list(business.products.values_list("category", flat=True).distinct()) if business else []
        self.fields["category"].widget.attrs["list"] = "category-list"
        self.category_choices = sorted(set(cats))
        self._style()

    def _auto_sku(self):
        import re
        cat = (self.data.get("category") or "MAH").strip()
        prefix = re.sub(r"[^A-Za-z]", "", cat.replace("'", ""))[:3].upper() or "MAH"
        n = Product.objects.filter(business=self.business).count() + 1
        while Product.objects.filter(business=self.business, sku=f"{prefix}-{n:04d}").exists():
            n += 1
        return f"{prefix}-{n:04d}"

    def clean_sku(self):
        sku = (self.cleaned_data.get("sku") or "").strip()
        if not sku:
            return self.instance.sku if self.instance.pk and self.instance.sku else self._auto_sku()
        qs = Product.objects.filter(business=self.business, sku__iexact=sku)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("Bu SKU allaqachon mavjud")
        return sku

    def clean_barcode(self):
        code = self.cleaned_data.get("barcode", "").strip()
        if code:
            qs = Product.objects.filter(business=self.business, barcode=code)
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise forms.ValidationError("Bu barkod boshqa mahsulotga biriktirilgan")
        return code

    def clean(self):
        data = super().clean()
        if (data.get("stock_quantity") or 0) > 10_000_000:
            self.add_error("stock_quantity", "Juda katta qiymat")
        if (data.get("selling_price") or 0) > 10**10:
            self.add_error("selling_price", "Juda katta qiymat")
        price, cost = data.get("selling_price"), data.get("purchase_cost")
        if price is not None and cost is not None and cost > price:
            self.add_error("purchase_cost", "Tannarx sotish narxidan yuqori — zarar bilan sotiladi")
        return data


class SaleForm(StyledMixin, forms.Form):
    product = forms.ModelChoiceField(label="Mahsulot", queryset=Product.objects.none())
    date = forms.DateField(label="Sana", widget=forms.DateInput(attrs={"type": "date"}))
    quantity = forms.IntegerField(label="Miqdor", min_value=1, max_value=100000)
    unit_price = forms.DecimalField(label="Narx (so'm)", min_value=0, max_value=10**10, required=False,
                                    help_text="Bo'sh qoldirsangiz mahsulot narxi olinadi")
    discount_pct = forms.DecimalField(label="Chegirma %", min_value=0, max_value=100, initial=0, required=False)

    def __init__(self, *a, business=None, **kw):
        super().__init__(*a, **kw)
        self.fields["product"].queryset = business.products.filter(is_active=True)
        self._style()


class ImportForm(StyledMixin, forms.Form):
    file = forms.FileField(label="CSV fayl")
    reduce_stock = forms.BooleanField(label="Ombor qoldig'idan ayirish", required=False,
                                      help_text="Faqat bugungi yangi savdolar uchun. Tarixiy ma'lumotda o'chiring")
    shift_to_today = forms.BooleanField(label="Kaggle sanalarini bugungacha surish", required=False, initial=True,
                                        help_text="Eski datasetlar (2013–2017) bugungi kunga to'g'ri kelishi uchun")
    store = forms.IntegerField(label="Kaggle do'kon raqami (Store Item)", min_value=1, max_value=10, initial=1,
                               required=False)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._style()
        self.fields["file"].widget.attrs["accept"] = ".csv,text/csv"


class BusinessForm(StyledMixin, forms.ModelForm):
    class Meta:
        model = Business
        fields = ["name", "business_type", "region", "city", "phone", "lead_time_days", "order_cycle_days", "share_benchmark"]

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._style()


class ExpenseForm(StyledMixin, forms.ModelForm):
    class Meta:
        model = Expense
        fields = ["date", "category", "amount", "note"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._style()


class PartnerProfileForm(StyledMixin, forms.ModelForm):
    class Meta:
        model = PartnerProfile
        fields = ["role", "offers", "needs", "preference"]
        widgets = {"offers": forms.TextInput(), "needs": forms.TextInput()}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._style()


class RestockForm(StyledMixin, forms.Form):
    quantity = forms.IntegerField(label="Kelgan miqdor", min_value=1, max_value=1000000)
    note = forms.CharField(label="Izoh", required=False, max_length=200)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._style()


class ListingForm(StyledMixin, forms.ModelForm):
    class Meta:
        model = Listing
        fields = ["kind", "product", "title", "quantity", "unit", "price", "min_order", "delivery_days", "note"]
        widgets = {"note": forms.TextInput()}

    def __init__(self, *a, business=None, **kw):
        super().__init__(*a, **kw)
        self.business = business
        self.fields["product"].queryset = business.products.filter(is_active=True).order_by("name") if business else Product.objects.none()
        self.fields["product"].required = False
        self.fields["product"].empty_label = "— bog'lanmagan —"
        self.fields["product"].help_text = "Sotilsa ombordan avtomatik ayiriladi, sotib olinsa qo'shiladi"
        self.fields["price"].help_text = "Sotaman: 1 birlik narxi. Sotib olaman: to'lashga tayyor narx"
        self.fields["quantity"].help_text = "Sotaman: bera oladigan miqdor. Sotib olaman: kerakli miqdor"
        self._style()

    def clean(self):
        c = super().clean()
        p = c.get("product")
        if p and c.get("kind") == "sell" and c.get("quantity") and c["quantity"] > p.stock_quantity:
            self.add_error("quantity", f"Omboringizda {p.stock_quantity} {p.unit} bor")
        if c.get("min_order") and c.get("quantity") and c["min_order"] > c["quantity"]:
            self.add_error("min_order", "Minimal buyurtma umumiy miqdordan katta bo'lmasin")
        return c


class OfferForm(StyledMixin, forms.Form):
    quantity = forms.IntegerField(label="Miqdor", min_value=1, max_value=1_000_000)
    unit_price = forms.DecimalField(label="Narx (1 birlik, so'm)", min_value=0, max_digits=14, decimal_places=0)
    delivery_days = forms.IntegerField(label="Yetkazish (kun)", min_value=0, max_value=60)
    my_product = forms.ModelChoiceField(label="Ombordagi mahsulotim", queryset=Product.objects.none(), required=False,
                                        empty_label="— bog'lanmagan —")
    note = forms.CharField(label="Izoh", max_length=300, required=False)

    def __init__(self, *a, business=None, **kw):
        super().__init__(*a, **kw)
        if business:
            self.fields["my_product"].queryset = business.products.filter(is_active=True).order_by("name")
        self._style()
