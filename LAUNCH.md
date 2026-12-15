# Going public: launch plan

This is the short path from "works on my Mac" to "anyone can sign up and pay". SETUP.md has the
click-by-click detail for each service; this file is the order to do things in and the honest state of
what has and hasn't been proven on live services.

## 1. What is already proven

| Area | How it was checked |
|---|---|
| Report flow (enter site, find competitors, comparison table, fixes, advice) | Real runs on teamsupply.uk, mocktestroom.com and wavesstudios.com on the local copy, with live DataForSEO data (four rounds of fixes from those runs, PR 15) |
| SEO audit, full-site crawl, coverage score | Same real runs, plus 355+ automated tests |
| Shopify AI-visit and sales queries | Accepted by the real teamsupply.uk store (6 Dec 2026), which had no AI visits yet, so non-zero figures haven't been seen |
| Billing, sign-in, digests, jobs, account delete/export, unsubscribe, legal pages | Automated tests only, against a fake Stripe and no real email |
| Chrome extension | Automated tests and a real-Chromium test on local test shops |

## 2. Not yet proven (do these before announcing)

Each needs an account or key that only you can create. None have been run against the real service from this project yet.

1. **Public server (Render).** Deploy with the blueprint (SETUP.md step 1). Check `/health` and the home page.
2. **Email (Resend).** Verify your domain, then sign in on the live site with your own email. Check the link arrives,
   isn't in spam, and that the digest's "Unsubscribe" link works.
3. **Payments (Stripe), test mode first.** Run the Growth trial with card 4242 4242 4242 4242, cancel it in
   "Manage billing", and check the account page follows. Then repeat step 3 of SETUP.md in live mode and buy
   Starter once with a real card and refund yourself.
4. **AI advice (Anthropic key).** Run one report and check the advice cites evidence (E1, E2...).
5. **Legal details.** Set `COMPANY_NAME`, `COMPANY_ADDRESS`, `SUPPORT_EMAIL` (and `COMPANY_NUMBER`/`VAT_NUMBER` if you have them).
   Read `/privacy` and `/terms` yourself. They're written to match what the code does, but they're a starting point,
   not legal advice: if you can, have them checked, especially the VAT and refund lines.
6. **ICO fee.** UK businesses that process personal data usually have to pay the ICO data protection fee (£52 a year
   for most small businesses at the time of writing). Check at ico.org.uk/for-organisations/data-protection-fee/.
7. **`/admin` > Launch checklist** shows no red crosses.

## 3. Can come after launch

- **Shopify one-click fixes:** register the app and run `shopify app deploy` (docs/auto-fix.md). Until then the Fixes page
  offers paste-ready fixes and "done for you", which work on any site.
- **Google Search Console and Bing:** create a Google OAuth client (docs/measurement.md). Until then the AI results page
  shows Shopify data and the Bing CSV upload.
- **Chrome extension:** `scripts/package_extension.sh https://your-live-address`, then publish (SETUP.md step 8). Do this
  after the site is live, because its links and privacy policy point at the live address.
- **Our own signed crawler (Web Bot Auth):** register with Shopify once the site is live (SETUP.md step 5a).

## 4. Day-one watch list

- `/admin`: failed jobs, DataForSEO spend per day (budget cap `DATAFORSEO_DAILY_BUDGET_USD`, default $5).
- `MAX_REPORTS_PER_HOUR` (default 30) caps free reports site-wide, so a spike can't run up the data bill.
- Sentry alerts, if `SENTRY_DSN` is set.
- Rough cost per free report with live data: about $0.40. 100 free reports = about $40.

## 5. What changed for launch (this release)

- `/privacy`, `/terms`, `/contact`, linked from every page footer, with a consent line on sign-up.
- `/robots.txt`, `/sitemap.xml`, canonical and Open Graph tags, and `noindex` on private pages (reports, dashboard...).
- A friendly "Page not found" page instead of raw JSON.
- One-click unsubscribe in digest emails (link and `List-Unsubscribe` headers, which Gmail and Yahoo expect from bulk senders),
  and Reply-To set to `SUPPORT_EMAIL`.
- Anonymous reports are deleted after `ANON_REPORT_DAYS` (90), as the privacy policy says.
- The report's sign-up box no longer promises "Free for 14 days" and "one email a week": signing up there gives the Free plan,
  whose digest is monthly.
- `/admin` launch checklist.
