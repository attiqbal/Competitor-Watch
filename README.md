# Competitor Watch (MVP)

A simple tool for UK Shopify store owners:

1. **Enter your website.** The app works out what you sell, finds the stores you compete with on Google,
   and shows a side-by-side table: estimated Google visits, keywords, top-3 and top-10 rankings, products and prices.
2. **Get advice.** Plain-English fixes for your store, and how to win each competitor's customers,
   plus the Google searches your competitors win and you don't.
3. **Watch them weekly.** Enter your email and we check those competitors every day, then email you each Monday
   with their price changes, new and removed products, page and SEO changes, and Google ranking moves, explained in plain English.
4. **Free Chrome extension.** One-click SEO, product schema and AI-search audit of any page (the same 60+ rules as the web app),
   plain-English fixes, and a side-by-side compare with any competitor page. Runs locally. See [extension/README.md](extension/README.md).

## How it's built (deliberately simple)

| Part | What it is |
|---|---|
| Web app | One Python app (FastAPI) with plain HTML pages. No separate frontend. |
| Database | One SQLite file (`data/app.db`). No database server. |
| Background jobs | A small job queue stored in the same SQLite file, with retries, run by worker threads inside the app. A scheduler queues the daily checks, the weekly digest and a nightly backup. No Redis. |
| Accounts | Sign-in by single-use email link. Account page with plan, billing, data export and delete. |
| Payments | Stripe Checkout and customer portal: Free, Starter £19, Growth £49 (14-day trial), Agency £129. |
| Production | Rate limits, security headers, cross-site form protection, request ids in logs, optional Sentry, CI on every PR. |
| Competitor data | Reads each store's public home page, `sitemap.xml` and product pages (not Shopify's `.json` feeds). Respects robots.txt. |
| Search data | [DataForSEO](https://dataforseo.com): finds competitors, traffic estimates, keyword rankings. Optional. |
| AI | Claude writes the advice and the digest explanations. Optional: without a key it uses simple rules. |
| Email | [Resend](https://resend.com). Optional: without a key, digests show in the dashboard. |
| Extension | Plain JavaScript Chrome extension (Manifest V3, no build step) in `extension/`. Runs locally, sends nothing anywhere. |

Every outside service is optional, so the app runs on your laptop with no accounts at all.

## Run it on your computer

You need Python 3.11+.

```sh
./run.sh
```

Then open http://localhost:8000. Without an email key, the sign-in link is shown on screen.

## Put it online

See [SETUP.md](SETUP.md) for step-by-step instructions (about 20 minutes, ~£6/month on Render).

## Tests

```sh
. .venv/bin/activate && python -m pytest -q          # app tests (uses a fake local shop and fake Stripe)
node tests/extension/test_engine.js                    # extension engine (robots.txt, scoring, rule parity)
node tests/extension/e2e.js                            # loads the extension in Chromium and audits test shops (needs Playwright)
```

## Web app pages

Server-rendered pages (Jinja) with one stylesheet (`app/static/style.css`) and a small script (`app/static/app.js`). No build step.

- `/` landing page with the "enter your website" form (`?url=` and `?competitors=` prefill it)
- `/r/<token>` the report: a live progress screen while it runs, then scorecard, your rank, fixes, how to win each competitor's customers, missed searches, SEO health, AI answers and price check
- `/sample` a made-up report (`app/demo.py`) so visitors can see what they'll get
- `/dashboard`, `/account`, `/pricing`
- `/fixes` "Fix it for me": one-click Shopify fixes (Growth+), ready-to-paste fixes for any site, and "done for you" requests (see `docs/auto-fix.md`)
- `app/report_view.py` turns the report data into what the page shows; every field is optional

Screenshots: `node scripts/screenshots.js http://localhost:8000 out/` (seed a demo account first with `python -m scripts.seed_demo you@example.com`).

## Code map

- `app/main.py` – web pages and routes
- `app/analysis.py` – the "enter your website" report
- `app/crawler.py` – reads store pages (home, sitemap, products)
- `app/diff.py` – spots what changed between two checks
- `app/intel/` – the competitor intelligence engine (see below)
- `app/seo/` – the SEO audit engine (61 rules, Core Web Vitals, `/api/seo/...`)
- `app/fixes/` – one-click fixes: Shopify connect and writes, AI/rule drafts, apply/undo, paste-ready fixes (`docs/auto-fix.md`)
- `shopify-app/` – the Shopify app config and its theme app extension (Product JSON-LD app embed)
- `app/ai.py` – Claude client used for advice and digest wording
- `app/jobs.py` – daily check, weekly digest, scheduler, job handlers
- `app/tasks.py` – the background job queue (retries, priorities, survives restarts)
- `app/plans.py` – plans, prices and limits
- `app/billing.py` – Stripe checkout, portal and webhook
- `app/account.py` – account page, data export, delete account
- `app/admin.py` – `/admin`: users, plans, jobs, backups
- `app/security.py` – rate limits, security headers, cross-site form protection, request ids
- `app/observability.py` – logging and Sentry
- `app/web.py` – shared page helpers (templates, signed-in user)
- `app/db.py` – the SQLite tables; `app/migrate.py` – numbered schema changes
- `app/backup.py` – nightly database backup
- `extension/` – the Chrome extension (see `extension/README.md`)

## Competitor intelligence (`app/intel/`)

| Module | What it does |
|---|---|
| `niche.py` | Works out what you sell and who for, from your own pages (product names count most), plus the searches Google ties to your site. |
| `discovery.py` | Finds competitors three ways (search overlap, live Google results for your niche, ones you type in), drops marketplaces, publishers and review sites, reads each candidate's site, and keeps the ones that sell similar things, each with a plain reason. |
| `dataforseo.py` | DataForSEO client: rankings, keyword gaps, traffic estimates, backlinks, live Google results with AI Overviews, AI Mode, ChatGPT and Gemini answers. Caches every response, logs every cost and stops at a daily budget. |
| `visibility.py` | AI-search visibility: which shops ChatGPT, Gemini and Google's AI Overviews name or cite for your niche, and your share against competitors. |
| `pricing.py` | Your typical price against each competitor's, and like-for-like product matches. |
| `tracking.py` | Sales (a crossed-out "was" price), home-page offers, price history, Google ranking moves on searches you also rank for, and how important each change is. |
| `evidence.py` | Turns everything collected into numbered facts (E1, E2, …) and checks claims against them. |
| `advice.py` | What to improve and how to win each competitor's customers. Claude must cite evidence; any point that cites nothing, uses a number not in its evidence, or names a site we have no data on is dropped and replaced by rule-based advice built from the evidence. |
| `digest.py` | Weekly digest: the moves that matter, linked to your own products where a competitor's price change hits something you sell, and "your moves this week". Same evidence checks. |
| `report.py` | Runs the whole "enter your website" analysis. |

**No DataForSEO account yet?** Set `DATAFORSEO_MODE=demo` to run everything on recorded sample responses
(`app/intel/fixtures/`, shapes taken from DataForSEO's published API spec). Reports say clearly that the figures are samples.
With a login, the default is live, and `DATAFORSEO_DAILY_BUDGET_USD` (default $5) caps spend.

Rough cost of one full analysis with live data: about $0.40 (Labs calls for you and up to 3 competitors, backlinks for every site (about $0.17 of it),
3 Google searches with AI Overviews, 3 ChatGPT and 3 Gemini answers). Repeat analyses within a week reuse cached data.

## Public pages and launch

`/privacy`, `/terms` and `/contact` read the operator's details from `COMPANY_NAME`, `COMPANY_ADDRESS` and `SUPPORT_EMAIL`.
`/robots.txt` and `/sitemap.xml` list the public pages; every other page carries `noindex`. Digest emails have a one-click
unsubscribe (`/unsubscribe/<signed token>`, RFC 8058). `/admin` shows a launch checklist of missing settings.
See [LAUNCH.md](LAUNCH.md) for the steps to go public and what has and hasn't been tested on live services.

## Known limits

- Some Shopify stores refuse unregistered crawlers. The app slows down, accepts the store owner's crawler signature,
  and falls back to DataForSEO's crawler (see SETUP.md, step 5a). If a store still blocks us, the report says so.
- One store per account, competitors per plan (`app/plans.py`), 30 products tracked per competitor
  (all products are still checked for new/removed).
