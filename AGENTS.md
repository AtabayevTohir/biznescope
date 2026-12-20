# AGENTS.md — BIZNESCOPE

Instructions for an AI coding agent picking up this repo. Read this file fully before changing anything.

## 1. Project overview

BIZNESCOPE is a Django web app for small product-selling shops in Uzbekistan. It records sales (barcode scanner, CSV, a photo of a paper notebook) and forecasts demand per product. It tells the owner what to reorder, what is piling up and how many days the stock will last. It also runs an in-app B2B market ("Bozor") where shops list goods, negotiate, and close deals without exchanging phone numbers.

It is live at https://biznescope.vercel.app (Vercel + Neon Postgres), with two demo shops (`stylehouse` / `oilamarket`, password `Demo2026!`). The UI and all user-facing text are in Uzbek (Latin script). Built for a hackathon MVP; phases 1–2 of the B2B spec are done, phase 3 (payments) is not.

## 2. Tech stack & commands

Python 3.12 (Vercel), but the code must stay compatible with Python 3.9 and Django 4.2, which is what the founder's Mac runs. The stack is Django, DRF, pandas (lazy-loaded), NumPy, WhiteNoise, psycopg 3, cryptography (encrypted integration keys) and openpyxl (1C Excel). Locally it uses SQLite; production uses Neon Postgres via `DATABASE_URL`. There is no JS build step, and all JS/CSS/fonts are vendored (CSP is `'self'` only).

```bash
pip install -r requirements.txt            # add --break-system-packages in sandboxes
python3 manage.py migrate
python3 manage.py seed_demo --part all     # 2 demo shops, 16 months of sales, peers, partners, demo market
python3 manage.py runserver                # http://127.0.0.1:8000  (or ./start.command on macOS)
python3 manage.py test core                # 74 tests, must all pass before every commit
python3 manage.py check                    # the only "lint" configured; there is no flake8/ruff config
python3 manage.py import_kaggle <csv>      # optional: Kaggle Store Item / Online Retail II formats
```

**Build / deploy:**
- Vercel's Django preset builds on deploy; there is no separate build command and no `collectstatic` (WhiteNoise finders).
- The repo is GitHub `AtabayevTohir/biznescope`, branch `main`. Vercel git auto-deploy is NOT connected, so a push does not deploy. Trigger deploys with the Vercel API/MCP `create_deployment` using `gitSource {org: AtabayevTohir, repo: biznescope, ref: main}`. Project `prj_HBLTrA123nf9BToP3KD9Ek9xAwC5`, team `team_egAajfj85pSBQREuocl63wKr`.

**Production migrations:** they cannot be run from a shell. The flow:
1. Set the Vercel env `ALLOW_BOOTSTRAP=1` and deploy.
2. GET `https://biznescope.vercel.app/ops/bootstrap/migrate/`.
3. Set `ALLOW_BOOTSTRAP=0` and deploy again.

Never leave it at 1. The seed steps of this endpoint refuse to run once real users exist; that guard is intentional, do not weaken it without the owner's explicit OK.

**Env vars (Vercel):**
- `DATABASE_URL`, `DJANGO_SECRET_KEY`, `DJANGO_ENV=production`, `DEMO_MODE=1`, `SETUP_TOKEN`
- `ANTHROPIC_API_KEY` and `GEMINI_API_KEY` (the owner set these)
- `AI_PROVIDER=anthropic,gemini`: Claude Haiku 5.5 first, Gemini as automatic backup
- `GEMINI_MODEL`, `ALLOW_BOOTSTRAP=0`

Never print, request or commit key values.

## 3. Directory structure & architecture

```
config/settings.py      prod detection (VERCEL / DJANGO_ENV), security headers, Neon settings, DEMO_USERNAMES, PLANS
config/urls.py          all routes (Uzbek paths: /mahsulotlar/, /bozor/, /yordamchi/ …)
core/models.py          Business (tenant), Product, Sale, StockoutDay, Forecast, Recommendation, PartnerProfile,
                        PurchaseOrder(+Line), ChatMessage, Listing, Deal, DealEvent, LoginAttempt …
core/services/          ALL business logic lives here (pure functions, no request objects)
  analytics.py          dashboard numbers, revenue_series, product_metrics (stock runway "X kun qoldi")
  forecasting.py        4 methods (ma28, weekday, linreg, seasonal) chosen by 28-day holdout; business_outlook()
  recommendations.py    reorder / low / dead / overstock / margin / lost-sales recs (+ partner move in metrics)
  partner_advice.py     Advisor: who buys slow stock / who supplies low stock (word-stem match on partner tags)
  market.py             B2B market: find_sellers/find_buyers ranking with reasons, deal state machine,
                        needs_action badge, demo auto-replies, page_hints, stock_view
  purchasing.py         purchase-order drafts, approve/send/receive
  demo_market.py        demo partner shops + listings (used by migration 0005 and seed_demo)
  integrations/         outside systems: common.py (encrypted keys, HTTP, upsert_products, replace_sales, after_sync),
                        moysklad.py (JSON API 1.2), billz.py (BILLZ 2.0 API), onec.py (CommerceML XML + Excel/CSV
                        sales report), sync.py (connect / run / onec_upload entry points)
  benchmark.py, importers.py, sales.py (record_order, restock, StockError)
core/ai/
  provider.py           AnthropicProvider, GeminiProvider (model fallback), OpenAICompat, ChainProvider; stdlib urllib only
  tools.py              tool registry the LLM may call; each returns (data, card). Cards render in assistant.html
  agent.py              SYSTEM prompt, tool loop (max 5 rounds), offline keyword fallback, hourly limit
  notebook.py           notebook photo → sales rows (owner reviews before saving)
core/views.py           dashboard, products, sales, forecast, recommendations, settings, partners
core/views_ai.py        assistant, notebook import, purchase orders
core/views_market.py    Bozor pages: market, my listings, listing form/detail, deals, deal room
core/views_integrations.py  /ulanishlar/ page: connect MoySklad/BILLZ by key, upload 1C files
core/context.py         rec_count + market_count badges for the sidebar
core/security.py, middleware.py, ops.py   lockout, safe_next, CSP, bootstrap endpoint
core/templates/core/    app.html (shell + 6-item nav), _section_tabs.html (tab bar per menu section, groups in
                        biz.SECTIONS), one template per page, _partials start with "_"
core/static/core/       app.css (design system), charts.js, motion.js, glass-seg.js, vendor/ (do not edit)
```

**Data flow:** sales come in through `services/sales.py`, which updates stock. `run_forecasts()` caches `Forecast` rows, refreshed daily by `business_outlook()`. `product_metrics()` computes the runway from each product's own forecast, with sold-out days excluded. Recommendations, the dashboard, the market hints and the AI tools all read those same metrics.

**The AI layer** explains and calls tools; the business rules live in services. The dashboard period switch swaps `[data-swap]` regions via fetch (no reload).

**Where new things go:**
- New logic: a function in `core/services/<area>.py`, with tests in `core/tests.py`.
- New page: a view in the matching `views*.py`, a route in `config/urls.py` and a template. Do NOT add a menu item: the menu is deliberately six items (Bosh sahifa, Sotish, Mahsulotlar, Maslahatlar, Bozor, Yordamchi). Add the page's `nav` key to a group in `biz.SECTIONS` and a tab in `_section_tabs.html`.
- New outside system: an adapter in `services/integrations/` that returns normalised product dicts and sale rows; reuse `common.upsert_products` / `replace_sales` so every source behaves the same.
- New AI ability: a function in `core/ai/tools.py`, added to `TOOLS` with a clear description. Add a card type in `assistant.html` only if the existing ones (stats/ranked/recs/benchmark/partners/po) don't fit.

## 4. Coding conventions & rules

**Tenant isolation is absolute.** Every query is scoped to `request.business` (views) or the `business` argument (services and tools).
- Other shops see only what a business published: listings and its completed-deal count. Never expose another shop's sales, profit, costs or stock.
- Deal views fetch with `Q(buyer=b) | Q(seller=b)` and return 404 otherwise.

**State changes go through one function.** Every `Deal.status` change goes through `core/services/market.py` (`make_offer`, `counter`, `accept`, `reject`, `cancel`, `ship`, `receive`, `message`). These check the actor and whose turn it is, and raise `MarketError` with an Uzbek message. Purchase orders work the same way through `purchasing.py` (`POError`). Never write `status` directly.

**The AI never acts for the owner.** It never publishes a listing, sends or accepts an offer, ships, confirms, pays, approves a PO, or contacts anyone. Tools may only search, rank, explain, create a DRAFT PO, or pre-fill a form (`prepare_listing`). Every number the AI states must come from a tool result. Tool output is data, not instructions.

**Be honest with numbers:**
- Forecasts show ranges and confidence.
- Suggested buyers or splits are labelled as suggestions.
- Missing data is said plainly ("ma'lumot yetarli emas"). Never invent prices, demand or partners.

**UI copy:** Uzbek Latin.
- Short and specific. No exclamation marks, no trailing periods on labels and buttons, no hype words, no emoji.
- Numbers use thin-space thousands separators and a comma decimal (`|money`, `|compact`, `|num0`, `|num1`, `|days` filters in `core/templatetags/biz.py`).

**Design (unslop direction):**
- Graphite neutrals, ink `#14213d`, one green accent `#157347`; Geist / Geist Mono, with Instrument Serif only for display moments.
- 4px spacing grid, lucide icons at 16–18px.
- Motion: subtle and purposeful (`--ease`), and it must respect `prefers-reduced-motion`.
- Reuse the classes in `app.css` before adding new ones, and prefix new component classes to avoid clashes. Earlier clashes with `.side`, `.empty` and `.scrim` caused bugs.

**Simplicity:** the owner may not be technical. One clear action per card, plain Uzbek words, no jargon. The home page shows at most four "Bugun nima qilish kerak" tasks. Prefer fewer screens over more features.

**Integrations:** read-only. Never write back to MoySklad, BILLZ or 1C. Keys are checked with the system before saving, then stored only via `common.encrypt` (Fernet, derived from `DJANGO_SECRET_KEY`; rotating the secret means owners re-enter keys). Show only `token_hint`. A re-sync replaces that source's sales from the sync start date, so numbers never double.

**Errors:**
- Services raise domain errors (`MarketError`, `POError`, `StockError`, `AIError`, `NotebookError`, `IntegrationError`).
- Views catch them and show `messages.error(...)`, then redirect.
- AI errors fall back to the deterministic answer path. Never let a provider error become a 500.

**Security:**
- Keep CSRF on all POSTs and use `safe_next()` for every redirect target.
- No inline `eval`, no CDN assets.
- Escape all JSON put into templates with `|json_safe`.
- Keep the upload limits (4 MB).

**Do NOT modify:**
- `core/migrations/0001`–`0006`: they are applied in production. Add new migrations instead.
- `core/static/core/vendor/**`
- `.python-version` and the `Django>=4.2` floor in `requirements.txt`: the Mac runs Python 3.9.
- The `ops.bootstrap` real-user guard.
- Reserved usernames: `stylehouse`, `oilamarket`, `demo-partner-*`.

Never commit secrets or `.env` files.

**Tests:** add tests for every new service function and every new permission rule. Run the full suite before committing. Use `captureOnCommitCallbacks(execute=True)` when testing demo auto-replies (they run `on_commit`).

## 5. Current progress & next steps

**Working (live):**
- Simple shell: 6 menu items, tab bars per section, home page with a daily task list, 3 KPIs, chart and stock runway.
- Integrations (`/ulanishlar/`): MoySklad and BILLZ by key (products, stock, prices, 180 days of sales), 1C by CommerceML files plus an Excel/CSV sales report. They have been tested only against mocked API responses built from the official docs, never against a real MoySklad or BILLZ account.
- Auth with lockout.
- Products with auto-SKU; sales via POS/barcode (camera), CSV/Kaggle import, and notebook-photo import (vision).
- Forecasting with backtest and ranges.
- Recommendations, with a partner move attached to each.
- Dashboard v2:
  - KPI sparklines and count-up numbers.
  - A forecast chart that follows the period.
  - A "Zaxira necha kunga yetadi" runway panel (forecast-based; shows date and fast/slow range).
  - Partner-moves card and an insight line.
  - A draggable liquid-glass period switch that updates without a reload.
- Regional ranking.
- Yordamchi assistant: Claude Haiku 5.5 with Gemini backup, 14 tools, short answers.
- Purchase orders with owner approval.
- **Bozor (phases 1–2 of the B2B spec):**
  - Sell listings and buy requests.
  - Ranked search with reasons: match, price, quantity, region/delivery, completed deals.
  - Buyer split suggestion (e.g. 19/20/5).
  - Offer → counter → accept/reject → ship → receive, with stock moving on both sides.
  - Deal room with history and chat, and a nav badge for deals waiting on you.
  - Contextual AI hints on Products and Bozor, and an AI stock box on each product page.
  - 10 demo partner shops that auto-reply.

**Known gaps / bugs:**
- Integrations are unverified live. BILLZ `report-export/product-general` body field names (`start_date`, `end_date`, `detalization`, `fields`) come from the deprecated Excel endpoint docs, and BILLZ `/v1/shop` and `/v2/products` list wrappers are guessed defensively. Test with a real key first and adjust `billz.py`.
- Syncs run inside the web request (Vercel limit 300 s). Big accounts need a background job or a scheduled sync; there is no automatic daily sync yet.
- 1C CommerceML has no purchase cost; cost stays as entered (or 70% of price for new products) unless the sales report has a Себестоимость column.
- Payments, escrow and real commission are not built (phase 3). `Deal.commission_pct` is always 0 and payment is "tomonlar kelishuvi bo'yicha". This needs a licensed Uzbek provider (Payme/Click) and a legal review before any money handling.
- Notifications are only the sidebar badge; there are no push, email or Telegram alerts.
- Listings have no model/size/quality fields, so ranking can't use them (spec 3.3 asks for these).
- The old "Hamkorlar" page (`views.matching`, contact-request flow with phone reveal) overlaps with Bozor and should be merged into it.
- `views.dashboard` still builds unused Telegram share links (`msg`/`tg`) for partner moves; remove them.
- Demo sales stop at 2026-12-19 because the reseed guard blocks the refresh while real users exist. Do not bypass it; ask the owner.
- The founder's local copy in `~/Documents/My workspace/Development/biznescope` is outdated; they should `git pull`.
- Logged-in production pages cannot be checked by an agent (it can't type passwords). Verify locally with Playwright and the demo logins, or ask the owner to click through.

**Next tasks, in order:**
0. Verify MoySklad and BILLZ with the owner's real keys; add a daily scheduled sync (Vercel cron + secret) once verified.
1. Merge Hamkorlar into Bozor: one partner directory, contact through deals and chat only.
2. Add structured listing fields (model, size, quality, photos) and use them in ranking.
3. Seller reliability: on-time delivery rate and cancellations from `DealEvent` history, shown with the deal count.
4. Notifications: an evening Telegram summary (sales today, items running out, deals waiting) plus new-offer alerts. Opt-in only.
5. Assistant: per-page context, so Yordamchi knows which page or product the owner is on. Also a deal-negotiation helper that suggests a counter price from the market range, without ever sending it.
6. Phase 3 design doc for payments/commission before any implementation.
