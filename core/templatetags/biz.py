from datetime import date, datetime

from django import template
from django.utils.safestring import mark_safe

register = template.Library()

MONTHS = ["yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul", "avgust", "sentabr", "oktabr", "noyabr",
          "dekabr"]
MONTHS_SHORT = ["yan", "fev", "mar", "apr", "may", "iyun", "iyul", "avg", "sen", "okt", "noy", "dek"]


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


@register.filter
def money(v):
    """113108200 -> '113 108 200'"""
    n = _num(v)
    return f"{round(n):,}".replace(",", "\u202f")


@register.filter
def compact(v):
    """113108200 -> '113,1 mln'"""
    n = _num(v)
    a = abs(n)
    if a >= 1e9:
        s = f"{n / 1e9:.2f} mlrd"
    elif a >= 1e6:
        s = f"{n / 1e6:.1f} mln"
    elif a >= 1e4:
        s = f"{n / 1e3:.0f} ming"
    else:
        s = f"{round(n):,}".replace(",", "\u202f")
    return s.replace(".", ",")


@register.filter
def num1(v):
    return f"{_num(v):.1f}".replace(".", ",")


@register.filter
def num0(v):
    return f"{round(_num(v)):,}".replace(",", "\u202f")


@register.filter
def change(v):
    """Signed % with class, e.g. <span class='pos'>+12,3%</span>"""
    if v is None:
        return mark_safe('<span class="muted">—</span>')
    n = _num(v)
    cls = "pos" if n > 0.05 else "neg" if n < -0.05 else "muted"
    sign = "+" if n > 0 else ""
    return mark_safe(f'<span class="{cls}">{sign}{n:.1f}%</span>'.replace(".", ","))


@register.filter
def uzdate(v, fmt="long"):
    if isinstance(v, str):
        try:
            v = date.fromisoformat(v)
        except ValueError:
            return v
    if isinstance(v, datetime):
        v = v.date()
    if not v:
        return ""
    if fmt == "short":
        return f"{v.day}-{MONTHS_SHORT[v.month - 1]}"
    return f"{v.day}-{MONTHS[v.month - 1]}, {v.year}"


@register.filter
def pct_of(v, total):
    t = _num(total)
    return 0 if not t else max(0.0, min(100.0, _num(v) / t * 100))


@register.filter
def get(d, k):
    try:
        return d.get(k)
    except AttributeError:
        return None


@register.filter
def wmape_label(v):
    if v is None:
        return "—"
    return f"±{_num(v) * 100:.0f}%"


@register.filter
def days(v):
    """Days of stock as people say it: '<1' instead of '0'."""
    if v is None:
        return "—"
    n = _num(v)
    return "<1" if n < 1 else f"{n:.0f}"


@register.filter
def runs_out_text(d):
    """Run-out date in words: bugun / ertaga / 26-dek."""
    if not d:
        return ""
    from core.services.analytics import today
    delta = (d - today()).days
    if delta <= 0:
        return "bugun tugaydi"
    if delta == 1:
        return "ertaga tugaydi"
    return f"{uzdate(d, 'short')} tugaydi"


@register.inclusion_tag("core/_runway.html")
def runway(days, lead=7, runs_out=None):
    if days is None:
        return {"cls": "long", "text": "sotuv yo'q", "w": 0, "title": "Oxirgi 30 kunda sotilmagan"}
    d = _num(days)
    if d < lead:
        cls = "short"
    elif d < lead + 7:
        cls = "near"
    elif d > 120:
        cls = "long"
    else:
        cls = "ok"
    text = "1 kundan kam" if d < 1 else (f"{d:.0f} kun qoldi" if d < 999 else "999+ kun")
    title = f"Taxminan {uzdate(runs_out)} tugaydi" if runs_out else ""
    return {"cls": cls, "text": text, "w": max(4, min(100, d / 60 * 100)), "title": title}


@register.filter
def css(v):
    """Locale-proof number for inline CSS (always a dot)."""
    return f"{_num(v):.2f}"


@register.filter
def json_safe(v):
    import json
    from django.core.serializers.json import DjangoJSONEncoder
    s = json.dumps(v, cls=DjangoJSONEncoder)
    # Same escaping as Django's json_script: nothing can close the <script> or start HTML.
    s = s.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    s = s.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return mark_safe(s)


@register.filter
def region(code):
    from core.models import Business
    return dict(Business.REGION_CHOICES).get(code, code)


@register.filter
def mul(a, b):
    return _num(a) * _num(b)


_VERB_ME = {"accept": "qabul qildingiz", "reject": "rad etdingiz", "cancel": "bekor qildingiz", "ship": "jo'natdingiz",
            "receive": "qabul qilib oldingiz", "offer": "taklif", "counter": "qarshi taklif", "message": "xabar"}


@register.filter
def verb(event, me_id):
    """Event action in the right person: 'Siz qabul qildingiz' / 'Urganch Tekstil qabul qildi'."""
    if event.actor_id == me_id:
        return _VERB_ME.get(event.action, event.get_action_display().lower())
    return event.get_action_display().lower()


@register.simple_tag
def vstatic(path):
    """Static URL with the deploy version, so browsers can cache it for a long time."""
    from django.conf import settings
    from django.templatetags.static import static
    return f"{static(path)}?v={settings.STATIC_VERSION}"


# Six menu items; each groups a few pages that share a tab bar at the top
SECTIONS = {
    "sell": {"pos", "notebook", "sales", "import", "integrations"},
    "advice": {"recs", "po", "forecast"},
    "market": {"market", "matching", "ranking"},
}


@register.filter
def section(nav):
    for name, navs in SECTIONS.items():
        if nav in navs:
            return name
    return nav
