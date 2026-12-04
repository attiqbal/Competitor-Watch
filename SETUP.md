# Setup guide (no coding needed)

This gets Competitor Watch online with its weekly emails working. Allow about 20 minutes.

## What you need to sign up for

| Service | What it's for | Cost |
|---|---|---|
| [Render](https://render.com) | Runs the app | Starter plan ~$7/month + 1 GB disk ~$0.25/month |
| [Resend](https://resend.com) | Sends sign-in and digest emails | Free up to 3,000 emails/month |
| [Anthropic Console](https://console.anthropic.com) | AI advice and explanations | Pay as you go; pennies per report/digest |
| [DataForSEO](https://dataforseo.com) | Finds competitors and Google rankings | Pay as you go, $50 minimum top-up; roughly 10–15p per report, about 3p per competitor per week |

You can start with only Render and add the others later. Without them the app still works:
you type competitors in yourself, advice uses simple rules, and digests appear in the dashboard instead of email.

## Step 1: Deploy on Render

1. Sign in to Render with your GitHub account.
2. Click **New > Blueprint**, pick the `competitor-watch` repository, and click **Apply**.
   Render reads `render.yaml` and creates the web service with a disk for the database.
3. When it asks for environment values, fill in what you have (see below). You can add the rest later
   under the service's **Environment** tab. Every change restarts the app automatically.
4. Once deployed, copy your app's address (like `https://competitor-watch.onrender.com`)
   and set it as `APP_URL`.

## Step 2: Email (Resend)

1. Create a Resend account and add your domain under **Domains** (it gives you DNS records to add at your domain provider).
2. Create an API key under **API Keys**.
3. In Render set `RESEND_API_KEY` to the key, and `EMAIL_FROM` to e.g. `Competitor Watch <digest@yourdomain.co.uk>`.

Until your domain is verified, Resend only delivers to your own email address. That's fine for testing.

## Step 3: AI (Anthropic)

1. In the Anthropic Console create an API key and add some credit.
2. In Render set `ANTHROPIC_API_KEY`.

## Step 4: Search data (DataForSEO)

1. Create a DataForSEO account. Your API login and password are in the dashboard under **API Access**
   (they are different from your website password).
2. In Render set `DATAFORSEO_LOGIN` and `DATAFORSEO_PASSWORD`.
3. To test for free first, also set `DATAFORSEO_SANDBOX=1` (returns dummy data). Remove it to go live.

## Step 5: Check it works

1. Open your app, enter your own store's address and click **Analyse my store**.
2. Enter your email at the bottom of the report and click the sign-in link you receive.
3. On the dashboard, click **Check competitors now**, wait a few minutes, then **Send my digest now**.
   The first check only records how each site looks; changes appear from the second check onwards.

## Step 6: The Chrome extension

1. To try it: in Chrome go to `chrome://extensions`, turn on **Developer mode**, click **Load unpacked** and choose the `extension` folder.
   (Links in it point at `http://localhost:8000` until you build the store version.)
2. Build the store zip with your live address: `scripts/package_extension.sh https://your-app-address`.
   This writes `dist/competitor-watch-extension-1.0.0.zip`.
3. Publish it in the [Chrome Web Store developer dashboard](https://chrome.google.com/webstore/devconsole) (one-off $5 fee).
   Everything you need to paste or upload is in `extension/store/`: `listing.md` (name, description, permission
   justifications, data-use answers), the screenshots, promo tiles and `privacy-policy.html` (put it online and paste its address).
   The extension only asks for "active tab", scripting and storage up front, plus access to a competitor's site when you compare, so review is usually quick.

## Changing settings

All settings are environment variables (see `.env.example`). Useful ones:

- `MAX_COMPETITORS_PER_USER` (default 5)
- `MAX_PRODUCTS_PER_COMPETITOR` (default 30)
- `DIGEST_DAY` / `DIGEST_HOUR` (default `mon` / `8`, UK time)
- `AI_MODEL` (default `claude-opus-5-5`; a cheaper Claude model can be set here)

## Backups

Everything is in one file on the Render disk: `/data/app.db`. Render keeps daily disk snapshots on paid plans.
