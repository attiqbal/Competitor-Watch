# AI search results: measuring, not just auditing

The `/results/ai` page (code in `app/measure/`) answers "is AI search actually sending us anything?" with four
sources. Each is optional; the page says what's missing and how to connect it.

| Card | Source | What it shows | What it can't show |
|---|---|---|---|
| Visits and sales from AI assistants | Shopify: ShopifyQL `FROM sessions` by referrer (`read_reports`), `orders` with `customerJourneySummary` (`read_orders`) | AI visits by assistant this 28 days vs the 28 before, AI visit conversion vs search, orders and sales after an AI visit, average order value | Copilot in Bing and Google AI Overviews / AI Mode send visitors as bing.com / google.com, so they count as search. Orders without a recorded visit are "unknown", never AI. `read_orders` only reaches 60 days. |
| How often AI answers cite you | The stored weekly AI-answer runs (`ai_visibility_runs`) | Cited % and named % per engine per week | A sample of your chosen questions, asked once per run |
| Google Search Console | Search Analytics API, read-only OAuth | Clicks, impressions, CTR, position, top searches, question-style searches, 28 days vs 28 before | Google mixes AI Overviews and AI Mode into web search numbers with no filter |
| Bing and Copilot | Webmaster API `GetQueryStats` with the user's API key; AI Performance CSV upload | Bing clicks/impressions by query (4 weeks vs 4), Copilot citations by page or grounding query | Bing has no API for AI Performance yet, so citations come from the CSV the user downloads |

A weekly job (`measure_refresh`, queued from `jobs.weekly_refresh`) saves a snapshot of each connected source in
`measure_snapshots`, so the page can show weekly trends. "Refresh numbers" runs it now (6 times an hour at most).
Snapshots are pruned to 52 per user and source.

## Setup

**Shopify.** The app now asks for `read_orders` and `read_reports` as well (config `SHOPIFY_SCOPES`,
`shopify-app/shopify.app.toml`). Run `shopify app deploy` after pulling this. Stores connected before must
connect again; the page shows a "Connect again" link when a store's token lacks the scopes. For a public app,
orders count as protected customer data: in the Partner/Dev Dashboard, request access under
"API access > Protected customer data" (level 1 is enough; we read order totals, dates and visit sources, never
names, emails or addresses).

**Google Search Console.**
1. In Google Cloud Console, create a project, enable the **Google Search Console API**.
2. Set up the OAuth consent screen (External; scope `.../auth/webmasters.readonly`).
3. Create an OAuth client ID of type **Web application** with redirect URI `APP_URL/measure/google/callback`.
4. Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in the server's environment.
Until the consent screen is verified by Google, only listed test users can connect.

**Bing.** Nothing to set on the server. Each user pastes their own API key from Bing Webmaster Tools >
Settings > API access. It's stored encrypted, like Shopify tokens.

## What has been tested

- Unit tests with mocked Shopify, Google and Bing responses (`tests/test_measure.py`).
- The ShopifyQL sessions query and the orders query were run read-only against teamsupply.uk on 2026-12-06:
  both are accepted by Shopify. The store had no AI visits and no orders in the period, so the AI and sales
  numbers have not yet been seen with real non-zero data.
- Google OAuth and Bing's API have not been run against the real services (no Google OAuth client exists
  yet, and no Bing key was used). The Bing AI Performance CSV parser has been tested on files shaped like
  Bing's on-screen tables, not a real download.
