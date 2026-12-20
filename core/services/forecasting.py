"""Demand forecasting engine.

For every product we build a daily demand series from stored sales, mark stockout days as
missing (zero sales on those days are not zero demand), and compare several simple methods on
the most recent 28 days that the methods never saw during fitting (time-based holdout, no
leakage). The method with the lowest MAE on that holdout is refit on the full history and used
for the next 30 days. Ranges come from the holdout errors, so a noisy product gets a wide range.

Methods
- ma28        moving average of the last 28 days
- weekday     average of the last 8 values for each weekday (captures weekly rhythm)
- linreg      linear regression on time trend + weekday dummies (last 120 days)
- seasonal    same period last year, scaled by how this year compares to last year.
              Used only when there are more than 14 months of history.
"""
import math
from datetime import timedelta

import numpy as np


class _LazyPandas:
    """pandas is the slowest import on a serverless cold start; load it on first use only."""
    def __getattr__(self, name):
        import pandas
        globals()["pd"] = pandas
        return getattr(pandas, name)


pd = _LazyPandas()
from django.db.models import Sum

from core.models import Forecast, Product, StockoutDay
from core.services.analytics import today

HOLDOUT = 28
HORIZON = 30
Z80 = 1.2816

METHOD_LABELS = {
    "ma28": "Harakatlanuvchi o'rtacha (28 kun)",
    "weekday": "Hafta kunlari bo'yicha o'rtacha",
    "linreg": "Chiziqli regressiya (trend + hafta kuni)",
    "seasonal": "Mavsumiy (o'tgan yil + joriy daraja)",
    "insufficient": "Ma'lumot yetarli emas",
}
MIN_TRAIN = {"ma28": 28, "weekday": 28, "linreg": 56, "seasonal": 365 + 56}


# ---------- methods: each takes a pd.Series (DatetimeIndex, NaN = unknown) and returns h floats

def _ma28(y, h):
    v = np.nanmean(y.values[-28:])
    return np.full(h, 0.0 if np.isnan(v) else v)


def _weekday(y, h):
    recent = y.iloc[-56:]
    means = recent.groupby(recent.index.dayofweek).mean()
    overall = np.nanmean(recent.values)
    start = y.index[-1] + pd.Timedelta(days=1)
    out = []
    for i in range(h):
        dow = (start + pd.Timedelta(days=i)).dayofweek
        v = means.get(dow, np.nan)
        out.append(overall if (v is None or np.isnan(v)) else v)
    return np.nan_to_num(np.array(out, dtype=float))


def _linreg(y, h):
    recent = y.iloc[-120:]
    mask = ~recent.isna()
    t = np.arange(len(recent))
    dow = recent.index.dayofweek

    def feats(tt, dd):
        X = np.zeros((len(tt), 7))
        X[:, 0] = tt
        for j in range(1, 7):
            X[:, j] = (dd == j).astype(float)
        return X

    # Ordinary least squares with an intercept (same model as scikit-learn's LinearRegression,
    # solved with NumPy so the serverless bundle stays small).
    X = feats(t[mask], dow[mask])
    X1 = np.column_stack([np.ones(len(X)), X])
    coef, *_ = np.linalg.lstsq(X1, recent.values[mask], rcond=None)
    future_t = np.arange(len(recent), len(recent) + h)
    start = y.index[-1] + pd.Timedelta(days=1)
    future_dow = pd.date_range(start, periods=h).dayofweek
    Xf = feats(future_t, future_dow)
    pred = np.column_stack([np.ones(len(Xf)), Xf]) @ coef
    # Damp the trend so a short burst is not extrapolated forever
    base = np.nanmean(recent.values[-28:])
    return 0.7 * pred + 0.3 * base


def _seasonal(y, h):
    smooth = y.rolling(7, center=True, min_periods=3).mean()
    last_year = []
    for i in range(1, h + 1):
        idx = len(y) - 364 + i - 1
        v = smooth.iloc[idx] if 0 <= idx < len(y) else np.nan
        last_year.append(v)
    last_year = np.array(last_year, dtype=float)
    now_level = np.nanmean(y.values[-56:])
    then_level = np.nanmean(y.values[-364 - 56:-364])
    ratio = now_level / then_level if then_level and then_level > 0 else 1.0
    ratio = float(np.clip(ratio, 0.5, 2.0))
    fallback = np.nanmean(y.values[-28:])
    last_year = np.where(np.isnan(last_year), fallback, last_year)
    return last_year * ratio


METHODS = {"ma28": _ma28, "weekday": _weekday, "linreg": _linreg, "seasonal": _seasonal}


def build_series(product, end_date):
    rows = (product.sales.filter(date__lte=end_date).values("date").annotate(q=Sum("quantity")).order_by("date"))
    rows = list(rows)
    if not rows:
        return None
    idx = pd.date_range(rows[0]["date"], end_date, freq="D")
    y = pd.Series(0.0, index=idx)
    for r in rows:
        y[pd.Timestamp(r["date"])] = float(r["q"])
    stockouts = StockoutDay.objects.filter(product=product, date__lte=end_date).values_list("date", flat=True)
    for d in stockouts:
        ts = pd.Timestamp(d)
        if ts in y.index and y[ts] == 0:
            y[ts] = np.nan
    return y


def backtest(y):
    """Fit each eligible method on everything except the last HOLDOUT days, score on those days."""
    train, test = y.iloc[:-HOLDOUT], y.iloc[-HOLDOUT:]
    results = {}
    for name, fn in METHODS.items():
        if train.notna().sum() < MIN_TRAIN[name] or len(train) < MIN_TRAIN[name]:
            continue
        pred = np.clip(fn(train, HOLDOUT), 0, None)
        mask = test.notna().values
        if mask.sum() < 7:
            continue
        err = test.values[mask] - pred[mask]
        mae = float(np.mean(np.abs(err)))
        # wMAPE on weekly totals: daily % errors are meaningless for slow sellers
        wk_actual = pd.Series(np.where(mask, test.values, 0)).groupby(np.arange(HOLDOUT) // 7).sum()
        wk_pred = pd.Series(np.where(mask, pred, 0)).groupby(np.arange(HOLDOUT) // 7).sum()
        wmape = float(np.abs(wk_actual - wk_pred).sum() / wk_actual.sum()) if wk_actual.sum() > 0 else None
        results[name] = {"mae": mae, "wmape": wmape, "sd": float(np.std(err)), "pred": pred.tolist()}
    return results


def forecast_product(product, end_date=None, horizon=HORIZON):
    end_date = end_date or (today() - timedelta(days=1))  # today is incomplete, never train on it
    y = build_series(product, end_date)
    known = 0 if y is None else int(y.notna().sum())
    base = {"product": product, "history_days": known, "horizon": horizon}

    if y is None or known < 14:
        mean = float(np.nanmean(y.values)) if (y is not None and known >= 7) else 0.0
        daily = [mean] * horizon
        return {**base, "method": "insufficient", "daily": daily, "qty": mean * horizon,
                "low": 0.0, "high": mean * horizon * 2, "mae": None, "wmape": None, "sd": None,
                "compared": {}, "confidence": "none", "trend_pct": 0.0,
                "note": "Ishonchli prognoz uchun kamida 14 kunlik savdo tarixi kerak"}

    results = backtest(y) if len(y) > HOLDOUT + 28 else {}
    if results:
        best = min(results, key=lambda k: results[k]["mae"])
    else:
        best = "ma28"
    daily = np.clip(METHODS[best](y, horizon), 0, None)
    qty = float(daily.sum())

    sd = results[best]["sd"] if results else float(np.nanstd(y.values[-28:]))
    half = Z80 * sd * math.sqrt(horizon)
    low, high = max(0.0, qty - half), qty + half

    wmape = results[best]["wmape"] if results else None
    if known < 56 or wmape is None:
        conf = "low"
    elif wmape < 0.25:
        conf = "high"
    elif wmape < 0.45:
        conf = "medium"
    else:
        conf = "low"

    last28 = np.nanmean(y.values[-28:])
    prev28 = np.nanmean(y.values[-56:-28]) if len(y) >= 56 else np.nan
    trend = float((last28 - prev28) / prev28 * 100) if prev28 and not np.isnan(prev28) and prev28 > 0 else 0.0

    note = ""
    if best != "seasonal" and len(y) < MIN_TRAIN["seasonal"] + HOLDOUT:
        note = "Mavsumiylik uchun 14 oydan ortiq tarix kerak, hozircha hisobga olinmadi"
    stockout_days = int(y.isna().sum())
    if stockout_days:
        note = (note + ". " if note else "") + f"{stockout_days} ta tovar tugagan kun o'qitishdan chiqarildi"

    return {**base, "method": best, "daily": daily.tolist(), "qty": qty, "low": low, "high": high,
            "mae": results[best]["mae"] if results else None, "wmape": wmape, "sd": sd,
            "compared": {k: {"mae": round(v["mae"], 3), "wmape": None if v["wmape"] is None else round(v["wmape"], 3)}
                         for k, v in results.items()},
            "confidence": conf, "trend_pct": trend, "note": note}


def run_forecasts(business):
    """Recompute and cache forecasts for all active products."""
    out = []
    for p in business.products.filter(is_active=True):
        f = forecast_product(p)
        Forecast.objects.update_or_create(
            product=p,
            defaults=dict(business=business, horizon_days=f["horizon"], method=f["method"], qty=f["qty"],
                          qty_low=f["low"], qty_high=f["high"], daily=[round(x, 3) for x in f["daily"]],
                          mae=f["mae"], wmape=f["wmape"], methods_compared=f["compared"],
                          confidence=f["confidence"], history_days=f["history_days"],
                          trend_pct=f["trend_pct"], note=f["note"][:240]))
        out.append(f)
    return out


def realized_price(product, days=90, recent=None):
    """Average price actually paid recently (after discounts). `recent`: {product_id: (revenue, qty)} from recent_sales()."""
    if recent is not None:
        r, q = recent.get(product.id, (0, 0))
    else:
        since = today() - timedelta(days=days)
        agg = product.sales.filter(date__gte=since).aggregate(r=Sum("total_revenue"), q=Sum("quantity"))
        r, q = agg["r"], agg["q"]
    if q:
        return float(r) / q
    return float(product.selling_price)


def recent_sales(business, days=90):
    since = today() - timedelta(days=days)
    rows = business.sales.filter(date__gte=since).values("product_id").annotate(r=Sum("total_revenue"), q=Sum("quantity"))
    return {x["product_id"]: (x["r"], x["q"]) for x in rows}


def business_outlook(business, ensure=True, history_days=90):
    """Totals for next 30 days plus chart series: `history_days` of history and 30 days forecast."""
    if ensure:
        fresh = Forecast.objects.filter(business=business)
        if fresh.count() < business.products.filter(is_active=True).count() or \
                (fresh.exists() and fresh.order_by("updated_at").first().updated_at.date() < today()):
            run_forecasts(business)
    fcs = list(Forecast.objects.filter(business=business, product__is_active=True).select_related("product"))
    horizon = HORIZON
    rev_daily = np.zeros(horizon)
    var_daily = np.zeros(horizon)
    total_rev = total_profit = 0.0
    rev_low_sq = 0.0
    rows = []
    recent = recent_sales(business)
    for f in fcs:
        p = f.product
        price = realized_price(p, recent=recent)
        cost = float(p.purchase_cost)
        d = np.array(f.daily[:horizon] + [0] * (horizon - len(f.daily)), dtype=float)
        rev_daily += d * price
        sd = ((f.qty_high - f.qty) / (Z80 * math.sqrt(horizon))) if f.qty_high > f.qty else 0
        var_daily += (sd * price) ** 2
        total_rev += f.qty * price
        total_profit += f.qty * (price - cost)
        rev_low_sq += ((f.qty_high - f.qty) * price) ** 2
        rows.append({"f": f, "price": price, "revenue": f.qty * price, "profit": f.qty * (price - cost)})

    end = today() - timedelta(days=1)
    start = end - timedelta(days=max(7, history_days) - 1)
    hist = dict(business.sales.filter(date__range=(start, end)).values_list("date").annotate(r=Sum("total_revenue")))
    labels, history = [], []
    d = start
    while d <= end:
        labels.append(d.isoformat())
        history.append(float(hist.get(d, 0)))
        d += timedelta(days=1)
    f_labels = [(today() + timedelta(days=i)).isoformat() for i in range(horizon)]
    band = Z80 * np.sqrt(var_daily)
    rev_range = Z80 * math.sqrt(sum(((r["f"].qty_high - r["f"].qty) / Z80 * r["price"]) ** 2 for r in rows)) if rows else 0
    with_metrics = [r["f"].wmape for r in rows if r["f"].wmape is not None]
    weights = [r["revenue"] for r in rows if r["f"].wmape is not None]
    agg_wmape = float(np.average(with_metrics, weights=weights)) if with_metrics and sum(weights) > 0 else None
    rows.sort(key=lambda r: -r["revenue"])
    return {
        "revenue": total_rev, "revenue_low": max(0, total_rev - rev_range), "revenue_high": total_rev + rev_range,
        "profit": total_profit, "rows": rows, "wmape": agg_wmape,
        "chart": {"labels": labels + f_labels, "history": history + [None] * horizon,
                  "forecast": [None] * (len(labels) - 1) + [history[-1] if history else 0] + rev_daily.round(0).tolist(),
                  "low": [None] * len(labels) + np.clip(rev_daily - band, 0, None).round(0).tolist(),
                  "high": [None] * len(labels) + (rev_daily + band).round(0).tolist(),
                  "split": len(labels)},
    }


def product_chart(product, f=None):
    end = today() - timedelta(days=1)
    y = build_series(product, end)
    f = f or forecast_product(product)
    hist_tail = y.iloc[-90:] if y is not None else pd.Series(dtype=float)
    labels = [d.date().isoformat() for d in hist_tail.index]
    history = [None if np.isnan(v) else float(v) for v in hist_tail.values]
    f_labels = [(today() + timedelta(days=i)).isoformat() for i in range(len(f["daily"]))]
    sd = f.get("sd") or 0
    return {"labels": labels + f_labels, "history": history + [None] * len(f_labels),
            "forecast": [None] * len(labels) + [round(v, 2) for v in f["daily"]],
            "low": [None] * len(labels) + [max(0, round(v - Z80 * sd, 2)) for v in f["daily"]],
            "high": [None] * len(labels) + [round(v + Z80 * sd, 2) for v in f["daily"]],
            "split": len(labels)}
