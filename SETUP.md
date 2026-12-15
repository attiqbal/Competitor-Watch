# Setup guide (no coding needed)

This gets Competitor Watch online, taking payments, with its weekly emails working.
Allow about an hour the first time. Do everything in **test mode** first; going live
is a short checklist at the end.

## What you need to sign up for

| Service | What it's for | Cost |
|---|---|---|
| [Render](https://render.com) | Runs the app | Starter plan ~$7/month + 1 GB disk ~$0.25/month |
| [Resend](https://resend.com) | Sends sign-in and digest emails | Free up to 3,000 emails/month |
| [Stripe](https://stripe.com) | Subscriptions and invoices | 1.5% + 20p per UK card payment, no monthly fee |
| [Anthropic Console](https://console.anthropic.com) | AI advice and explanations | Pay as you go; pennies per report/digest |
| [DataForSEO](https://dataforseo.com) | Finds competitors and Google rankings | Pay as you go, $50 minimum top-up |
| [Sentry](https://sentry.io) (optional) | Tells you when something breaks | Free tier is enough |

Render and Resend are required for a public server (nobody can sign in without email).
The rest can be added later; without them the app still works with simpler fallbacks.

## Step 1: Deploy on Render

1. Sign in to Render with your GitHub account.
2. Click **New > Blueprint**, pick the `competitor-watch` repository, and click **Apply**.
   Render reads `render.yaml` and creates the web service with a disk for the database.
   `SECRET_KEY` is generated for you.
3. Fill in the values it asks for (leave any you don't have yet blank, but see step 2 for email).
   Set `ADMIN_EMAILS` to your own email so you can open `/admin`.
4. Once deployed, copy your app's address (like `https://competitor-watch.onrender.com`)
   and set it as `APP_URL`. To use your own domain, add it under the service's **Settings > Custom Domains**
   and set `APP_URL` to that instead.

Every change to the environment restarts the app. Every merge to `main` on GitHub deploys automatically.

## Step 2: Email (Resend), required

1. Create a Resend account and add your domain under **Domains** (it gives you DNS records to add at your domain provider).
2. Create an API key under **API Keys**.
3. In Render set `RESEND_API_KEY` to the key, and `EMAIL_FROM` to e.g. `Competitor Watch <hello@yourdomain.co.uk>`.

Until your domain is verified, Resend only delivers to your own email address. That's fine for testing.
On a public (https) server the app refuses to start without `RESEND_API_KEY`, so that sign-in links are
never shown on screen.

## Step 3: Payments (Stripe)

Use **test mode** (the toggle at the top of the Stripe dashboard) until you're ready to take real money.

**3a. Create the plans.** In **Product catalogue > Add product**, create three products, each with
recurring GBP prices. Tick "Include tax in price" if you are VAT-registered.

| Product | Monthly price | Yearly price |
|---|---|---|
| Starter | £19 | £190 |
| Growth | £49 | £490 |
| Agency | £129 | (none) |

Each price has an id starting `price_...`. Copy them into Render:
`STRIPE_PRICE_STARTER_MONTHLY`, `STRIPE_PRICE_STARTER_YEARLY`, `STRIPE_PRICE_GROWTH_MONTHLY`,
`STRIPE_PRICE_GROWTH_YEARLY`, `STRIPE_PRICE_AGENCY_MONTHLY`.

**3b. API key.** **Developers > API keys**: copy the secret key (`sk_test_...`) into `STRIPE_SECRET_KEY`.

**3c. Webhook.** **Developers > Webhooks > Add endpoint**:
- Endpoint URL: `https://YOUR-APP/billing/webhook`
- Events: `checkout.session.completed`, `customer.subscription.created`, `customer.subscription.updated`,
  `customer.subscription.deleted`, `customer.subscription.paused`, `customer.subscription.resumed`,
  `invoice.payment_failed`
- Copy the signing secret (`whsec_...`) into `STRIPE_WEBHOOK_SECRET`.

**3d. Customer portal.** **Settings > Billing > Customer portal**: turn on "Customers can switch plans"
and add the three products, turn on cancellations with "At the end of the billing period" (the terms page promises this), and save. This is the "Manage billing" page.

**3e. Failed payments.** **Settings > Billing > Subscriptions and emails**: turn on Smart Retries and
the "failed payment" customer emails. A customer whose card fails keeps their plan while Stripe retries;
if every retry fails, Stripe cancels and the account drops to Free automatically.

**Test it:** open `/pricing`, start the Growth trial with card `4242 4242 4242 4242` (any future date, any CVC).
Your account page should show Growth and the trial end date within a few seconds.

How the plans work:
- **Free**: 1 competitor, checked weekly, monthly digest, 3 reports a month.
- **Starter £19**: 3 competitors, checked daily, weekly digest, 50 tracked keywords each.
- **Growth £49**: 10 competitors, 250 keywords each, keyword-gap report. New accounts get a 14-day free trial (card required, once per account).
- **Agency £129**: 30 competitors, 750 keywords each.
All limits live in `app/plans.py`. To give someone a paid plan for free, set
`COMPED_USERS=their@email.com:growth` (comma-separate several).

## Step 4: AI (Anthropic)

1. In the Anthropic Console create an API key and add some credit.
2. In Render set `ANTHROPIC_API_KEY`.

## Step 5: Search data (DataForSEO)

1. Create a DataForSEO account. Your API login and password are in the dashboard under **API Access**
   (they are different from your website password).
2. In Render set `DATAFORSEO_LOGIN` and `DATAFORSEO_PASSWORD`.
3. To test for free first, set `DATAFORSEO_MODE=sandbox` (dummy data), or `DATAFORSEO_MODE=demo` to run on
   recorded sample responses without any account. Remove it to go live.
4. `DATAFORSEO_DAILY_BUDGET_USD` (default 5) stops paid calls for the day once that much is spent.
   `/admin` shows the last 30 days of spend by endpoint.

## Step 5a: Stores that refuse the crawler (Shopify)

Since May 2026 Shopify gives bots that don't sign their requests its strictest rate limits, so product
pages often answer `429` to our crawler even when we go slowly. (Measured 4 Dec 2026 on teamsupply.uk and
wavesstudios.com: product pages refused our crawler on the first request, while the home page and
sitemap were fine.) The app handles it in this order:

1. **Polite crawling.** One request at a time per site, a gap between requests that doubles on each
   429/503 (or follows `Retry-After`), and after three refusals in a row it stops asking that site for a
   while. The crawler and the SEO audit share one download of each page within a report.
2. **The store owner's signature.** A Shopify store owner can let us in: Shopify admin > Online Store >
   Preferences > Crawler access > Create signature, then paste the two values on the app's account page
   (or, for your own stores on your own server, in `CRAWL_SIGNATURES`). We send it only to that domain and
   only on that account's reports. Signatures last up to 3 months.
3. **DataForSEO fallback.** A page that is still refused is read through DataForSEO's On-Page crawler
   (about $0.00015 a page, live mode only, capped by `ONPAGE_FALLBACK_MAX_PAGES`). The report labels these
   pages "Via DataForSEO". robots.txt rules that shut out CompetitorWatchBot or RSiteAuditor are respected.
4. **Our own signature (optional, for later).** Generate a key with `python3 scripts/make_bot_key.py`, set
   `WEB_BOT_AUTH_KEY` on the server (with an `https://` `APP_URL`) and the app signs every request and
   publishes its public key at `/.well-known/http-message-signatures-directory`. Shopify only lifts the
   limits for signed bots it has registered: submit the form linked from
   https://shopify.dev/changelog/bots-and-agents-should-identify-themselves-via-web-bot-auth once the app
   is live. Until Shopify confirms, signing alone may not help.

## Step 5b: Page speed (Google PageSpeed Insights)

The SEO audit measures Core Web Vitals through Google's free PageSpeed Insights API. The shared
no-key quota is usually used up, so create a key: Google Cloud console > APIs & Services > enable
"PageSpeed Insights API" > Credentials > Create API key. Set it as `PAGESPEED_API_KEY`.

## Step 6: Error alerts (Sentry, optional)

1. Create a Sentry project (platform: Python / FastAPI).
2. Copy its DSN into `SENTRY_DSN`. Errors in pages and background jobs then email you.

Every page response carries an `X-Request-ID`; error pages show it as a "Reference". Search the Render
logs for that id to see exactly what happened.

## Step 7: Check it works

1. Open your app, enter your own store's address and click **Analyse my store**.
2. Enter your email at the bottom of the report and click the sign-in link you receive.
3. On the dashboard, click **Check competitors now**, wait a few minutes, then **Send my digest now**.
   The first check only records how each site looks; changes appear from the second check onwards.
4. Open `/admin` to see users, plans, background jobs and backups.

## Step 8: The Chrome extension

1. To try it: in Chrome go to `chrome://extensions`, turn on **Developer mode**, click **Load unpacked** and choose the `extension` folder.
   (Links in it point at `http://localhost:8000` until you build the store version.)
2. Build the store zip with your live address: `scripts/package_extension.sh https://your-app-address`.
   This writes `dist/competitor-watch-extension-1.0.0.zip`.
3. Publish it in the [Chrome Web Store developer dashboard](https://chrome.google.com/webstore/devconsole) (one-off $5 fee).
   Everything you need to paste or upload is in `extension/store/`: `listing.md` (name, description, permission
   justifications, data-use answers), the screenshots, promo tiles and `privacy-policy.html` (put it online and paste its address).
   The extension only asks for "active tab", scripting and storage up front, plus access to a competitor's site when you compare, so review is usually quick.

## Going live checklist

- [ ] Resend domain verified, `EMAIL_FROM` uses it.
- [ ] Stripe: switch to live mode, redo step 3 with live keys, live price ids and a live webhook.
- [ ] `APP_URL` is your real https address (custom domain if you have one).
- [ ] `ADMIN_EMAILS` set; `/admin` opens for you.
- [ ] `SENTRY_DSN` set (recommended).
- [ ] Remove `DATAFORSEO_MODE` (or set it to `live`) and check `DATAFORSEO_DAILY_BUDGET_USD`.
- [ ] `COMPANY_NAME`, `COMPANY_ADDRESS` and `SUPPORT_EMAIL` set, so `/privacy`, `/terms` and `/contact` show who runs the service.
- [ ] `/admin` > Launch checklist shows no red crosses. Then work through [LAUNCH.md](LAUNCH.md).

## How it runs (and why it's this simple)

- **One process** runs the web pages, a scheduler, and background job workers. The scheduler only
  *queues* work; workers do it, retry failures (after 1, 4 and 16 minutes) and keep a record you can
  see in `/admin`. Queued jobs survive restarts and deploys. One worker is kept for things someone
  is waiting on (a report, "Check now"), so they never queue behind the nightly checks.
- **Schedule (UK time):** 02:30 backup and clean-up · 03:00 daily check (paid plans) ·
  20:00 the evening before digest day, a full check with Google rankings · 08:00 digest day, digests go out
  (weekly on paid plans, the first one of each month on Free).
- **Database:** one SQLite file on the Render disk. It comfortably handles thousands of customers on
  one server. Schema changes are numbered steps in `app/migrate.py` and apply themselves on start.
  Move to Postgres only when you need more than one server or zero-downtime deploys.
- **Security:** single-use sign-in links (valid one hour), "sign out on all devices", cross-site form
  protection, security headers, rate limits on sign-in and reports, a site-wide report cap that protects
  your DataForSEO and AI bills, and Stripe-hosted payments (card details never touch the server).
- **Your customers' data (UK GDPR):** the account page lets people download all their data and delete
  their account, which also cancels their subscription.

## Backups and restore

- Every night the app copies the database to `/data/backups/` and keeps the last 7 copies
  (`BACKUP_KEEP`). Render also snapshots the disk daily.
- **Back up now:** `/admin` > **Back up now**.
- **Restore:** in Render open the service's **Shell**, then
  `cp /data/backups/app-YYYYMMDD-HHMMSS.db /data/app.db` and restart the service.
  Or restore a whole-disk snapshot from the service's **Disks** tab.

## Changing settings

All settings are environment variables; `.env.example` lists every one with a note.

## Running the tests

```sh
./run.sh                                   # first time: sets up .venv
. .venv/bin/activate
ruff check app tests                       # lint
python -m pytest -q                        # app tests (fake local shop, fake Stripe)
node tests/extension/test_engine.js        # extension engine and rule parity
node tests/extension/e2e.js                # extension in real Chromium (needs Playwright)
```

GitHub runs all three, plus a Docker build, on every pull request (`.github/workflows/ci.yml`).
