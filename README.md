# BIZNESCOPE: hackathon MVP

**An AI sales adviser for small shops.** Shops record sales with a phone camera, a USB barcode scanner, manual entry, or a CSV file. BIZNESCOPE then forecasts the next 30 days and tells the owner what to reorder, what to discount, and which products are tying up cash.

Django + DRF · SQLite locally / Neon Postgres in production · pandas / NumPy · Chart.js · Uzbek interface · works offline (fonts and JS libraries are bundled).

---

## 1. Run it (macOS)

```bash
cd biznescope
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo          # ~10 s, creates 2 demo shops with 16 months of sales
python manage.py runserver
```

Open http://127.0.0.1:8000

| Login | Password | Shop |
|---|---|---|
| `stylehouse` | `Demo2026!` | STYLE HOUSE, clothing, Urganch (12 products) |
| `oilamarket` | `Demo2026!` | Oila Market, mini-market, Urganch (15 products) |

> **Run `seed_demo` again on the morning of the demo.** The data is generated relative to *today*, so "Bugun" (today), "7 kun" (7 days) and the stock runways stay current. It wipes and recreates only the two demo users.

Tests: `python manage.py test core` (45 tests: AI agent with a fake provider, notebook import, purchase orders, security, stock logic, owner isolation, CSV formats, forecast leakage, recommendations, k-anonymity, contact privacy).

### Phone camera scanning
Browsers only allow the camera on `localhost` or HTTPS. Two options:
- **Laptop webcam:** works directly at `127.0.0.1:8000`.
- **Phone:** expose the server over HTTPS, e.g. `ngrok http 8000`, then run with
  `DJANGO_CSRF_ORIGINS=https://<your-ngrok-domain> python manage.py runserver`.
- **USB/Bluetooth barcode scanner:** works everywhere with no setup. It types the code and presses Enter.

---

## 2. Kaggle data

The importer recognises three formats from the header row:

| Format | Columns | Where |
|---|---|---|
| BIZNESCOPE | `date, sku, quantity, unit_price[, discount_pct, unit_cost, order_ref, product_name, category, barcode]` | Template download on the Import page |
| Kaggle **Store Item Demand Forecasting Challenge** | `date, store, item, sales` | kaggle.com/competitions/demand-forecasting-kernels-only → `train.csv` |
| Kaggle / UCI **Online Retail II** | `Invoice, StockCode, Description, Quantity, InvoiceDate, Price, …` | search "Online Retail II UCI" on Kaggle (CSV version) |

Upload on the **Import** page, or use the command line:

```bash
python manage.py import_kaggle ~/Downloads/train.csv --user oilamarket --store 1
```

What the importer does with Kaggle files:
- **Shifts dates** so the newest row lands on yesterday (2013–2017 data becomes recent). The shift is a multiple of 7 days, so weekday patterns stay intact. You can turn this off.
- **Store Item:** imports one store (50 items) and gives the anonymous items grocery names and plausible so'm prices. The volumes are Kaggle's real numbers.
- **Online Retail II:** drops cancelled invoices (`C…`) and returns, keeps the 60 best-selling products, scales GBP prices into a so'm-like range, and groups lines by invoice so average order value works.

Tip: for the clearest forecast demo, register a fresh grocery shop and import `train.csv` store 1. That gives five years of real daily demand.

---

## 3. Demo script (about 3 minutes)

1. **Problem (20 s):** most small shops in Uzbekistan run on notebooks; owners order stock by feel.
2. **Dashboard (30 s):** log in as `stylehouse` and switch the period filters. The red strip at the top shows today's urgent actions.
3. **Live scan (30 s):** open *Kassa* (checkout), scan a product (or type `4781000000042`, the men's hoodie), then complete the sale. Open *Dashboard → Bugun*: revenue has gone up.
4. **Forecast (40 s):** open *Prognoz* (forecast) and click *Erkaklar xudisi* (men's hoodie). It shows history vs forecast, the 80% range, and which of the four methods won on the last 28 unseen days, with MAE and wMAPE.
5. **Recommendations (30 s):** open *Tavsiyalar* (recommendations): "order 127–164 units of the hoodie", "caps: 364 days of stock, stop ordering". Print the purchase order slip.
6. **Vision (30 s):** *Hududiy reyting* (regional ranking: percentile among comparable shops, synthetic peers, clearly labelled), then *Hamkorlar* (partners: accept Urganch Tekstil's request and the contacts unlock). Then the roadmap and pricing (landing page `/`).

Optional: log in as `oilamarket` to show the same engine on a grocery shop (bread, milk, ice cream seasonality).

---

## 4. How the MVP covers the weaknesses from the review

| Weakness | What the MVP does |
|---|---|
| "Who enters the data?" | Four entry paths: phone camera scan, USB scanner, manual form, CSV import (3 formats). An onboarding screen lets the owner pick one. |
| "Why not BILLZ / POS systems?" | Positioning on the landing page: the POS records, BIZNESCOPE advises. Targets shops still on notebooks or Excel. Comparison table and roadmap (phone scan → lightweight POS → integrations). |
| Clothing-only | `business_type` drives the forms (size and colour only for clothing, units for grocery). A second demo shop shows a mini-market. Benchmarks exist for 7 shop types. |
| Fake AI / over-promising | Time-based holdout (the last 28 days are never seen during fitting, and a test proves no leakage). Four methods compared, the best chosen per product. Forecasts shown as ranges with MAE/wMAPE and a confidence label. Seasonality is used only when there are more than 14 months of history. A "not a guarantee" notice. |
| Bad data | Stockout days are excluded from training (zero sales ≠ zero demand). Products with less than 14 days of history are flagged "not enough data". Predictions are clipped at 0. |
| Generic recommendations | 8 rule types, each computed from metrics: reorder quantity = forecast × (lead time + order cycle) + safety stock − stock, plus low stock, growth, decline, dead stock, overstock, low margin, and lost sales from stockouts. Each shows the money at stake. |
| Benchmark privacy | Only distributions are shown, never another shop's figures; k-anonymity (minimum 5 peers); an opt-out setting. Synthetic peers are labelled in the UI. |
| Matching / privacy | Score = supply↔demand tag overlap (60%) + role + region + category. Contacts unlock only after both sides accept. |
| No business model | Free / Pro plans on the landing page and in settings (`PLANS` in `config/settings.py`; **set your real price before the pitch**). |
| Net profit without expenses | Expenses module; net profit appears only when expenses exist. |

---

## 5. Project layout

```
config/settings.py            settings, plans, PostgreSQL via env vars (DB_ENGINE=postgresql …)
core/models.py                Business, Product, Sale, InventoryMovement, StockoutDay, Expense,
                              Forecast, Recommendation, Benchmark, PartnerProfile, PartnershipRequest
core/services/analytics.py    dashboard metrics, periods, product velocity
core/services/forecasting.py  series building, 4 methods, backtest, ranges, business outlook
core/services/recommendations.py  rule engine
core/services/benchmark.py    percentiles, ranking, partner matching
core/services/importers.py    CSV format detection + 3 importers
core/services/sales.py        record order with stock locking, delete, restock
core/api.py                   DRF: products, lookup, search, orders, forecast charts
core/management/commands/     seed_demo, import_kaggle
core/templates/core/          pages (Uzbek)
core/static/core/             app.css, charts.js, vendor/ (Chart.js, lucide, html5-qrcode, Geist fonts)
```

## 6. Judge questions: prepared answers

- **How accurate is it?** Each product is backtested on 28 days the model never saw. The dashboard shows weighted error (wMAPE) on weekly totals; on demo data it's about ±15–30% for clothing and ±10% for groceries. A low-confidence product gets a wider range.
- **Is the ranking data real?** The competitors are synthetic for the hackathon and labelled as such. Your own metrics are real. Real benchmarking grows as shops opt in.
- **What if a product just launched?** Under 14 days of history it is labelled "not enough data", and no reorder is suggested from it.
- **Why not deep learning?** Small shops have short, sparse series. Simple models backtested honestly beat complex ones here, and they can be explained to an owner.

## 7. AI agent (Yordamchi), notebook photos, purchase orders

**Yordamchi** (`/yordamchi/`): the owner asks in Uzbek, Russian or English, and the model answers by calling 9 tools built on the app's own engines: overview, top products, product details + forecast, forecast summary, recommendations, explain sales change, peer comparison, suppliers, draft purchase order. Answers come with evidence cards (numbers, sources, links). The model may only state numbers that came from a tool.

**Daftar rasmi** (`/daftar/`): upload a photo of a handwritten sales notebook. The vision model returns structured lines (item, quantity, price, total), each line is fuzzy-matched to a product with a confidence score, and the owner edits and confirms before anything is saved. Photos are never stored.

**Buyurtmalar** (`/buyurtmalar/`): purchase orders go draft → approved → sent → received. The assistant or the recommendations page can create a **draft**; only the owner approves it. The owner sends it to the supplier with one click (copy text or Telegram share), and receiving it adds the stock automatically.

### Setup
| Variable | Value |
|---|---|
| `ANTHROPIC_API_KEY` | main model, Claude Haiku 5.5 (`ANTHROPIC_MODEL`, default `claude-haiku-5-5`), prepaid credits from platform.claude.com |
| `GEMINI_API_KEY` | free key from aistudio.google.com, used as the automatic backup |
| `GEMINI_MODEL` | optional, default `gemini-flash-latest` |
| `AI_PROVIDER` | ordered list, default `anthropic,gemini`: the first provider that answers is used for the whole request. Also `openai_compat` for Grok / other OpenAI-compatible APIs (`AI_API_KEY`, `AI_MODEL`, `AI_BASE_URL`, default `https://api.x.ai/v1`) |

Without a key, the assistant still answers the quick questions through a deterministic path ("tayyor tahlil rejimi"), so the demo keeps working if the API is down or the venue Wi-Fi drops. Photo reading needs a key.

### Agent guardrails
- Tools are scoped to the signed-in shop: no raw SQL, no cross-shop access. Unknown tool arguments are dropped.
- Only one tool writes, and it creates a **draft**. Approve, send and receive are buttons the owner presses.
- The system prompt treats tool data (product names, notes) as data, not instructions, which mitigates prompt injection through product names.
- At most 5 tool rounds per question, 40 questions per shop per hour, 1000 characters per question.
- Model output is HTML-escaped before rendering; only **bold** and bullets are converted.
- API keys live only in server environment variables; the browser never sees them (CSP still allows only same-origin requests).
- Notebook uploads: 4 MB limit, image type checked from file bytes (JPEG/PNG/WEBP/HEIC), product ids re-validated against the shop on confirm.
- Free-tier Gemini data may be used by Google to improve its products: fine for demo data, but use a paid tier for real shops.

## 8. Deployment (Vercel + Neon)

- **Database:** Neon Postgres (Frankfurt, pooled endpoint). Django reads `DATABASE_URL`; server-side cursors are disabled for PgBouncer, and connections aren't kept between requests.
- **App:** Vercel Django preset, functions in `fra1` (next to the database), 300 s timeout. WhiteNoise serves static files straight from the app.
- **Environment variables** (set in the Vercel project, never committed): `DATABASE_URL`, `DJANGO_SECRET_KEY`, `DJANGO_ENV=production`, `DEMO_MODE`, `SETUP_TOKEN` (one-time).
- **First deploy:** open `/ops/setup/`, enter the setup token, click **Migrate**, then **Seed demo data**. Afterwards **delete `SETUP_TOKEN`** in Vercel and redeploy: the endpoint then returns 404.
- **Local development** still uses SQLite with no env vars: `python manage.py runserver`.

## 9. Security review: findings and fixes

| # | Finding | Risk | Fix |
|---|---|---|---|
| 1 | Hard-coded `SECRET_KEY`, `DEBUG` on by default, `ALLOWED_HOSTS=*` | Session forgery, stack traces with secrets, host-header attacks | Production refuses to start without `DJANGO_SECRET_KEY`/`DATABASE_URL`; DEBUG off by default in production; explicit host list |
| 2 | Open redirects via `next` (`//evil.com` passed the `startswith("/")` check; two views redirected to any POSTed URL) | Phishing through a trusted domain | `url_has_allowed_host_and_scheme` everywhere (`core/security.py: safe_next`) |
| 3 | No brute-force protection on login | Password guessing; the demo password is public | DB-backed lockout (5 failures per user / 20 per IP → 15 min), works across serverless instances |
| 4 | No HTTPS hardening | Cookie theft on HTTP | HSTS, SSL redirect, Secure + HttpOnly + SameSite cookies, proxy SSL header |
| 5 | No CSP / browser hardening | Script injection could load or exfiltrate anything | Strict CSP (self only, no external scripts or connections), `X-Frame-Options: DENY`, nosniff, Referrer-Policy, COOP, Permissions-Policy (camera on own origin only) |
| 6 | JSON in `<script>` only escaped `</` | XSS via data embedded in pages | Same escaping as Django's `json_script` (`<`, `>`, `&` → unicode escapes) |
| 7 | `innerHTML` with server strings on forecast and checkout pages | DOM XSS if those strings ever include user text | All dynamic values HTML-escaped |
| 8 | CSV export wrote product names as-is | Formula injection when opened in Excel | Cells starting with `= + - @` are neutralised |
| 9 | Import error showed raw exception text | Internal detail leakage | Generic message to the user, full trace in server logs |
| 10 | Unvalidated filters (`?start=abc`, `?product=x`) | 500 errors / DoS noise | Dates, ids and enums validated; bad input is ignored |
| 11 | Unbounded quantities and prices | Decimal overflow → 500, nonsense data | Max values on sale, restock and product forms |
| 12 | API create skipped per-shop SKU uniqueness | IntegrityError 500 | Serializer validation for SKU uniqueness and cost > price |
| 13 | Anyone could register `stylehouse`/`oilamarket`, and `seed_demo` would then wipe that account | Account takeover / data loss | Demo and admin-like usernames are reserved |
| 14 | DRF browsable API and no throttling | Info exposure, API abuse | JSON-only renderer in production, 600 requests/min per user |
| 15 | Weak password policy (8 chars, common-password check only) | Easy passwords | 10+ characters, plus similarity, common and numeric validators |
| 16 | Upload limits not suited to serverless | Memory exhaustion | 4 MB / 200k rows in production |
| 17 | No way to run migrations on serverless | Ad-hoc insecure workarounds | `/ops/setup/`: disabled unless a 32+ char token is set; constant-time compare; attempts throttled |
| 18 | scikit-learn + SciPy (~150 MB) | Large attack surface and function-size limit | Replaced with an identical NumPy least-squares fit |

Still open (accepted for the hackathon): the demo accounts are public, so anyone can change demo data (re-seed from `/ops/setup/` or run `seed_demo`); registration has no CAPTCHA; inline scripts still need `'unsafe-inline'` in the CSP.

## 10. Known limits (MVP)

- One user per business; no staff roles yet.
- Fiscal receipts / online cash-register integration are out of scope (phase 3).
- Synthetic demo data and synthetic peers; the importer works with real data.
- Sale prices are per line; there is no multi-currency support.
- Interface design pass follows *unslop* by Damir Sokolovsky (@heydamir), CC BY 4.0.
