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
| Scheduler | Runs inside the app: a daily check at 3am and the digest on Monday 8am (UK time). No queue, no Redis. |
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
. .venv/bin/activate && python -m pytest -q          # app tests (uses a fake local shop)
node tests/extension/test_engine.js                    # extension engine (robots.txt, scoring, rule parity)
node tests/extension/e2e.js                            # loads the extension in Chromium and audits test shops (needs Playwright)
```

## Code map

- `app/main.py` – web pages and routes
- `app/analysis.py` – the "enter your website" report
- `app/crawler.py` – reads store pages (home, sitemap, products)
- `app/diff.py` – spots what changed between two checks
- `app/seo.py` – DataForSEO: competitors, rankings, keyword gaps
- `app/ai.py` – Claude: advice and digest wording
- `app/jobs.py` – daily check, weekly digest, scheduler
- `app/db.py` – the SQLite tables
- `extension/` – the Chrome extension (see `extension/README.md`)

## Known limits of this first version

- Shopify has started rate-limiting unregistered bots. If a store blocks us, the dashboard shows the error.
  Next step: a paid fetch fallback (ScrapingBee/Firecrawl) for blocked stores.
- One store per account, up to 5 competitors, 30 products tracked per competitor (all products are still checked for new/removed).
- No billing yet (Stripe comes after the beta).
