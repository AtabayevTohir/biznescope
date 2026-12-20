"""1C: there is no one cloud API for all 1C setups, so we read what every 1C can produce.

1. CommerceML 2 exchange files, the format 1C uses to send its catalog to websites
   (1C → "Обмен с сайтом" / "Выгрузка товаров"): import.xml (catalog) and offers.xml (prices and stock).
2. A sales report saved from 1C as Excel (.xlsx) or CSV, e.g. "Продажи" / "Валовая прибыль" by product and day.
   Columns are recognised by their Russian, Uzbek or English names.

XML is parsed with defusedxml-style precautions: no DTDs or external entities are allowed."""
import csv
import io
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime

from .common import IntegrationError, dec

MAX_XML = 25 * 1024 * 1024
MAX_TABLE = 10 * 1024 * 1024


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _parse_xml(raw):
    if len(raw) > MAX_XML:
        raise IntegrationError("Fayl juda katta (25 MB dan oshmasin)")
    head = raw[:2000].decode("utf-8", "ignore").upper()
    if "<!DOCTYPE" in head or "<!ENTITY" in head:
        raise IntegrationError("Faylda ruxsat etilmagan XML qismlari bor")
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        raise IntegrationError("XML faylni o'qib bo'lmadi. 1C'dan CommerceML formatida qayta yuklang")


def _child(el, name):
    for c in el:
        if _local(c.tag) == name:
            return c
    return None


def _text(el, name, default=""):
    c = _child(el, name)
    return (c.text or "").strip() if c is not None and c.text else default


def _all(el, name):
    return [e for e in el.iter() if _local(e.tag) == name]


def parse_commerceml(import_xml=None, offers_xml=None):
    """Returns product items for common.upsert_products: ref, name, sku, barcode, category, unit, price, stock."""
    items = {}
    if import_xml:
        root = _parse_xml(import_xml)
        groups = {_text(g, "Ид"): _text(g, "Наименование") for g in _all(root, "Группа") if _text(g, "Ид")}
        for t in _all(root, "Товар"):
            ref = _text(t, "Ид")
            if not ref:
                continue
            grp = _child(t, "Группы")
            gid = _text(grp, "Ид") if grp is not None else ""
            unit = _child(t, "БазоваяЕдиница")
            unit_name = (unit.get("НаименованиеПолное") or unit.get("МеждународноеСокращение") or (unit.text or "")
                         if unit is not None else "")
            items[ref] = {"ref": ref, "name": _text(t, "Наименование"), "sku": _text(t, "Артикул"),
                          "barcode": _text(t, "Штрихкод"), "category": groups.get(gid, "1C"),
                          "unit": (unit_name or "dona").strip()[:8]}
    if offers_xml:
        root = _parse_xml(offers_xml)
        for o in _all(root, "Предложение"):
            ref = _text(o, "Ид")
            if not ref:
                continue
            base = ref.split("#")[0]        # characteristic offers look like <product>#<variant>
            it = items.setdefault(base, {"ref": base, "name": _text(o, "Наименование")})
            prices = _child(o, "Цены")
            if prices is not None:
                first = next((c for c in prices if _local(c.tag) == "Цена"), None)
                if first is not None:
                    it["price"] = dec(_text(first, "ЦенаЗаЕдиницу"))
            qty = _text(o, "Количество")
            if qty:
                it["stock"] = dec(it.get("stock", 0)) + dec(qty) if "#" in ref else dec(qty)
            if _text(o, "Штрихкод") and not it.get("barcode"):
                it["barcode"] = _text(o, "Штрихкод")
    if not items:
        raise IntegrationError("Faylda mahsulot topilmadi. import.xml va offers.xml fayllarini tanlang")
    return list(items.values())


# ------------------------------------------------------------------ sales report (Excel / CSV)

ALIASES = {
    "date": ["дата", "период", "день", "sana", "date", "kun"],
    "name": ["номенклатура", "товар", "наименование", "mahsulot", "nomi", "product", "name"],
    "sku": ["артикул", "код", "sku", "kod"],
    "barcode": ["штрихкод", "штрих-код", "barkod", "barcode", "ean"],
    "qty": ["количество", "кол-во", "кол.", "miqdor", "soni", "quantity", "qty"],
    "revenue": ["сумма продажи", "выручка", "сумма", "стоимость", "summa", "tushum", "revenue", "amount"],
    "cost": ["себестоимость", "tannarx", "cost"],
}


def _match_columns(header):
    cols = {}
    norm = [re.sub(r"\s+", " ", str(h or "")).strip().lower() for h in header]
    for key, names in ALIASES.items():
        for i, h in enumerate(norm):
            if i in cols.values():
                continue
            if any(h == n or h.startswith(n) for n in names):
                cols[key] = i
                break
    return cols


def _to_date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v or "").strip()
    for fmt, n in (("%d.%m.%Y %H:%M:%S", 19), ("%Y-%m-%d %H:%M:%S", 19), ("%d.%m.%Y", 10), ("%Y-%m-%d", 10),
                   ("%d/%m/%Y", 10), ("%d.%m.%y", 8)):
        try:
            return datetime.strptime(s[:n], fmt).date()
        except ValueError:
            continue
    return None


def _rows_from_file(name, raw):
    if len(raw) > MAX_TABLE:
        raise IntegrationError("Fayl juda katta (10 MB dan oshmasin)")
    if name.lower().endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        try:
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        except Exception:
            raise IntegrationError("Excel faylni o'qib bo'lmadi")
        ws = wb.worksheets[0]
        return [list(r) for r in ws.iter_rows(values_only=True)]
    for enc in ("utf-8-sig", "cp1251"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise IntegrationError("Fayl kodirovkasini aniqlab bo'lmadi")
    sep = ";" if text[:2000].count(";") > text[:2000].count(",") else ","
    return list(csv.reader(io.StringIO(text), delimiter=sep))


def parse_sales_table(name, raw):
    """1C reports often have title lines before the header: the header is the first row that names a quantity column."""
    rows = _rows_from_file(name, raw)
    head_i, cols = None, {}
    for i, r in enumerate(rows[:30]):
        c = _match_columns(r)
        if "qty" in c and ("name" in c or "sku" in c or "barcode" in c):
            head_i, cols = i, c
            break
    if head_i is None:
        raise IntegrationError("Jadvalda 'Количество' va 'Номенклатура' (yoki Артикул/Штрихкод) ustunlari topilmadi")
    if "date" not in cols:
        raise IntegrationError("Jadvalda sana ('Дата' yoki 'Период') ustuni yo'q. Hisobotni kunlar bo'yicha yuklang")
    out, skipped = [], 0
    g = lambda r, k: r[cols[k]] if k in cols and cols[k] < len(r) else None
    for r in rows[head_i + 1:]:
        d = _to_date(g(r, "date"))
        qty = dec(g(r, "qty"))
        if not d or qty <= 0:
            skipped += 1
            continue
        out.append({"date": d, "name": str(g(r, "name") or "").strip(), "sku": str(g(r, "sku") or "").strip(),
                    "barcode": str(g(r, "barcode") or "").strip(), "qty": qty,
                    "revenue": dec(g(r, "revenue")), "cost": dec(g(r, "cost"))})
    if not out:
        raise IntegrationError("Jadvalda savdo qatori topilmadi")
    return out, skipped
