"""Turn stock problems into partner moves.

Slow or excess stock:
  1. sell it to a partner whose NEEDS list contains it ("Bog'ot Bozor kepka qidirmoqda"),
  2. otherwise agree a return or swap with a partner who OFFERS it (usually the supplier),
  3. otherwise there is no partner move; the advice stays "discount it".
Running low:
  a partner who OFFERS it, preferring partners in the same region and ones already connected.

Matching is by words in the product name and category against the partner's tags, the same rule the
purchase-order supplier picker uses, so what we advise here and what a draft order picks agree.
"""
from core.models import PartnerProfile, PartnershipRequest
from core.services import benchmark
from core.services.purchasing import _words


def _connected_ids(me):
    ids = set()
    for a, b in PartnershipRequest.objects.filter(status="accepted").filter(
            from_profile=me).values_list("from_profile_id", "to_profile_id"):
        ids.add(b)
    for a, b in PartnershipRequest.objects.filter(status="accepted").filter(
            to_profile=me).values_list("from_profile_id", "to_profile_id"):
        ids.add(a)
    return ids


def _pending_ids(me):
    return set(PartnershipRequest.objects.filter(from_profile=me, status="pending").values_list("to_profile_id", flat=True))


# Words that say who a product is for or how it is packed, not what it is
GENERIC = {"ayollar", "erkaklar", "bolalar", "kiyim", "kiyimi", "dona", "litr", "gramm", "mahsulot", "mahsulotlar",
           "aksessuarlar", "oziq", "ovqat", "boshqa"}


def _key(words):
    return {w for w in words if w not in GENERIC}


def _same(a, b):
    """Uzbek adds suffixes (xudi -> xudisi, bluzka -> bluzkasi): compare the shared start."""
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 4 and long_.startswith(short)


def _hits(tags, words):
    words = _key(words)
    return sorted(t for t in tags if any(_same(a, b) for a in _key(_words(t)) for b in words))


class Advisor:
    """Loads the partner network once per page, then answers per product."""

    def __init__(self, business):
        self.me = benchmark.ensure_profile(business)
        self.partners = list(PartnerProfile.objects.exclude(pk=self.me.pk))
        self.connected = _connected_ids(self.me)
        self.pending = _pending_ids(self.me)

    def _rank(self, rows):
        rows.sort(key=lambda r: (r["profile"].pk not in self.connected, r["profile"].region != self.me.region,
                                 -len(r["hits"])))
        return rows

    def _card(self, row, kind, text):
        p = row["profile"]
        return {"kind": kind, "text": text, "partner": p, "hits": row["hits"],
                "connected": p.pk in self.connected, "pending": p.pk in self.pending,
                "phone": p.contact_phone if p.pk in self.connected else "",
                "same_region": p.region == self.me.region}

    def for_slow(self, product):
        words = _words(product.name)
        buyers = self._rank([{"profile": p, "hits": _hits(PartnerProfile.tags(p.needs), words)} for p in self.partners])
        buyers = [r for r in buyers if r["hits"]]
        if buyers:
            p = buyers[0]["profile"]
            return self._card(buyers[0], "sell",
                              f"{p.display_name} {', '.join(buyers[0]['hits'])} qidirmoqda — ortiqchasini ularga taklif qiling")
        sellers = self._rank([{"profile": p, "hits": _hits(PartnerProfile.tags(p.offers), words)} for p in self.partners])
        sellers = [r for r in sellers if r["hits"]]
        if sellers:
            p = sellers[0]["profile"]
            return self._card(sellers[0], "return",
                              f"{p.display_name} bilan qaytarish yoki boshqa tovarga almashtirish haqida kelishing")
        return None

    def for_low(self, product):
        words = _words(product.name)
        sellers = self._rank([{"profile": p, "hits": _hits(PartnerProfile.tags(p.offers), words)} for p in self.partners
                              if p.role in ("wholesaler", "manufacturer")])
        sellers = [r for r in sellers if r["hits"]]
        if not sellers:
            return None
        p = sellers[0]["profile"]
        return self._card(sellers[0], "buy", f"{p.display_name} {', '.join(sellers[0]['hits'])} yetkazib beradi — shu yerdan buyurtma bering")
