# One-click fixes ("Fix it for me")

The `/fixes` page turns audit findings into changes the owner approves. Three parts:

1. **Shopify one-click fixes** (Growth and Agency plans). The owner connects their store, we draft fixes
   from the store's own data, they review, edit, approve, and we apply them through Shopify's API.
   Every change can be undone.
2. **Ready-to-paste fixes** (every plan, any platform). We read a page and give the exact text/code
   and where to paste it on WordPress/WooCommerce, Wix, Squarespace, Webflow or plain HTML.
3. **Done for you** (every plan). A request form for bigger jobs. Requests are saved in `fix_requests`
   and emailed to `FIX_REQUESTS_EMAIL` (or the first `ADMIN_EMAILS` address). Quoting and payment are manual for now.

## What the Shopify app fixes

| Fix | How it's applied | Undo |
|---|---|---|
| Home page search title + meta description | shop metafields `global.title_tag` / `global.description_tag` (`metafieldsSet`) | `metafieldsDelete` back to the theme's default, or the old value |
| Product search title + meta description | `productUpdate(product: {seo})` | old values written back |
| Collection search title + meta description | `collectionUpdate(collection: {seo})` | old values written back |
| Collection intro text (when under 30 words) | `collectionUpdate(collection: {descriptionHtml})` | old HTML written back |
| Product image alt text (when empty) | `fileUpdate(files: [{id, alt}])` | old (empty) alt written back |
| Product data for Google (JSON-LD) | theme app extension `shopify-app/extensions/seo-schema` (an app embed the owner switches on; no theme code edited) | switch the embed off in the theme editor |

Safety rules (in `app/fixes/engine.py`):
- A scan never writes. Nothing is written until the owner approves that fix.
- Just before writing, we re-read the live value. If the owner changed it in Shopify since we drafted it, the fix becomes **stale** and is left alone.
- Undo only runs if the live value is still exactly what we wrote, so it never overwrites a newer edit.
- One scan drafts at most 60 product listings, 30 collections and 100 images, so the owner reviews a batch, not hundreds.

Drafts (`app/fixes/drafts.py`) are written by Claude when `ANTHROPIC_API_KEY` is set (alt text: Claude looks at the
product image), otherwise by plain rules. Either way the code checks lengths (title fits ~60 characters with the
theme's " – Shop name", description 70–155, alt ≤ 125) and throws away any draft that claims delivery, returns,
discounts, guarantees or "best/cheapest" unless the product data or the owner's **store facts** say so.

## Setting up the Shopify app (one-off, about 30 minutes)

Nothing below has been done yet; the code is tested against a fake Shopify, not a real store.

1. **Create the app.** In the [Shopify Dev Dashboard](https://dev.shopify.com/dashboard) create an app
   ("Competitor Watch SEO Fixes"). Note its **Client ID** and **Client secret**.
2. **Configure it** with `shopify-app/shopify.app.toml`: replace `REPLACE_WITH_CLIENT_ID` and
   `REPLACE_WITH_APP_DOMAIN` (your `APP_URL` host), then from `shopify-app/` run
   `shopify app deploy` (Shopify CLI). This sets the scopes (`read_products,write_products,write_files,read_orders,read_reports`; the last two are
   read-only and feed the AI-search results page, see docs/measurement.md),
   the redirect URL (`/shopify/callback`), the webhooks, and uploads the theme app extension.
3. **Set the server's environment** (Render > Environment):
   - `SHOPIFY_API_KEY` = Client ID, `SHOPIFY_API_SECRET` = Client secret
   - optional: `FIX_REQUESTS_EMAIL`, `TOKEN_ENCRYPTION_KEY` (a Fernet key; defaults to one derived from `SECRET_KEY`;
     changing either makes stored tokens unreadable and stores must reconnect)
   - optional: `SHOPIFY_API_VERSION` (default `2026-10`), `SHOPIFY_EMBED_HANDLE` (default `seo-schema`)
4. **Test on a development store** before any real store: connect it from `/fixes`, scan, apply a few fixes,
   check them in the Shopify admin, undo them, switch the app embed on and check a product page in
   Google's Rich Results Test.
5. **Distribution.** For our own customers, use the Dev Dashboard's distribution settings to share an install link,
   or list it in the Shopify App Store. App Store review has its own requirements (for example, how apps that
   run outside the Shopify admin are presented); check the current list before submitting.

### Tokens

We request **expiring offline tokens** (`expiring=1`), which Shopify requires for public apps created since
April 2026: the access token lasts about an hour, the refresh token about 90 days. Tokens are encrypted at
rest (`app/fixes/secrets.py`) and refreshed automatically before use (`engine.admin_for`). If the refresh
token runs out (store not used for 90 days) the owner is asked to connect again.

### Webhooks

`/shopify/webhooks/...` checks Shopify's HMAC signature on every call.
- `app/uninstalled`: forget the store's tokens; keep the fix history (pending fixes are dismissed).
- `shop/redact`: delete everything about the store.
- `customers/data_request`, `customers/redact`: acknowledged; we hold no data about a store's customers.

## Things to check on a real store (not testable here)

- That `productUpdate`/`collectionUpdate` with an empty `seo.title`/`seo.description` clears the field (used by undo when the original was blank).
- That `metafieldsSet` on the shop's `global.title_tag` works with our scopes (it did with the admin connector on teamsupply.uk, which has broader access).
- The app embed deep link (`/admin/themes/current/editor?context=apps&activateAppId=<client_id>/seo-schema`) opens with the embed on.
- The Liquid in `seo-schema.liquid` on Shopify's real renderer (tests render it with python-liquid and stubbed `json`/`image_url` filters).
- Throttling on a big catalogue (the client waits and retries on `THROTTLED`).
