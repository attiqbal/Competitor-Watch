# Competitor Watch (MVP)

A simple tool for UK Shopify store owners:

1. **Enter your website.** The app works out what you sell, finds the stores you compete with on Google,
   and shows a side-by-side table: estimated Google visits, keywords, top-3 and top-10 rankings, products and prices.
2. **Get advice.** Plain-English fixes for your store, and how to win each competitor's customers,
   plus the Google searches your competitors win and you don't.
3. **Watch them weekly.** Enter your email and we check those competitors every day, then email you each Monday
   with their price changes, new and removed products, page and SEO changes, and Google ranking moves, explained in plain English.
4. **Free Chrome extension.** One-click SEO check of any page, with a link back to the app.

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
| Extension | Plain JavaScript Chrome extension in `extension/`. Runs locally, sends nothing anywhere. |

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
node tests/extension/test_audit.js                     # extension check (needs Playwright)
```

## Web app pages

Server-rendered pages (Jinja) with one stylesheet (`app/static/style.css`) and a small script (`app/static/app.js`). No build step.

- `/` landing page with the "enter your website" form (`?url=` and `?competitors=` prefill it)
- `/r/<token>` the report: a live progress screen while it runs, then scorecard, your rank, fixes, how to win each competitor's customers, missed searches, SEO health, AI answers and price check
- `/sample` a made-up report (`app/demo.py`) so visitors can see what they'll get
- `/dashboard`, `/account`, `/pricing`
- `app/report_view.py` turns the report data into what the page shows; every field is optional

Screenshots: `node scripts/screenshots.js http://localhost:8000 out/` (seed a demo account first with `python -m scripts.seed_demo you@example.com`).

## Code map

- `app/main.py` – web pages and routes
- `app/analysis.py` – the "enter your website" report
- `app/crawler.py` – reads store pages (home, sitemap, products)
- `app/diff.py` – spots what changed between two checks
- `app/seo.py` – DataForSEO: competitors, rankings, keyword gaps
- `app/ai.py` – Claude: advice and digest wording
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
- `extension/` – the Chrome extension

## Known limits of this first version

- Shopify has started rate-limiting unregistered bots. If a store blocks us, the dashboard shows the error.
  Next step: a paid fetch fallback (ScrapingBee/Firecrawl) for blocked stores.
- One store per account, up to 5 competitors, 30 products tracked per competitor (all products are still checked for new/removed).
- No billing yet (Stripe comes after the beta).
