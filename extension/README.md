# Competitor Watch Chrome extension

One-click SEO, product schema and AI-search audit of the page you're on, with plain-English fixes and a side-by-side
compare with any competitor page. Manifest V3, plain JavaScript, no build step. Everything runs on the user's computer.

## What's in it

| Tab | What it shows |
|---|---|
| Overview | Score out of 100 and grade, scores for the 8 areas, the 3 fixes that matter most, speed measured on this visit, change since the last check |
| Fixes | Every issue, filterable by severity and area, with "how to fix", Shopify or WordPress steps, "Show on page" highlighting, copy, and links to Google's Rich Results Test and PageSpeed |
| AI search | AI readiness score; shoppers' words vs words AI crawlers see without JavaScript; which AI and search crawlers robots.txt allows; product data checklist against Google's merchant listing fields; structured data found |
| Page | Google result preview, social share preview, heading outline, top words and reading ease, links and images, technical facts |
| Compare | Paste a competitor page: both scores, "how to beat them" actions (price, review stars, product data, FAQs, AI access, speed, topic gaps), "where you're ahead", and a side-by-side table |

## How it works

- `engine/collect.js` reads facts from a page (no judgements). It's injected into the open tab when the user clicks
  the icon (`activeTab`). On a live page it also measures LCP/CLS, fetches the page's own HTML (what AI crawlers see),
  robots.txt, llms.txt, the sitemap, and checks up to 25 internal links.
- `engine/rules.js` is a line-by-line port of the web app's rules (`app/seo/rules.py`): same rule IDs, severities,
  wording and score formula (start at 100; critical −15 capped at −45, warning −5 capped at −30, tip −1 capped at −10).
  If you change a rule, change it in both places; `tests/extension/test_engine.js` checks the IDs and `rule_version` match.
  Extension-only: AIR-08 (AI crawlers see much less text than shoppers). Web-app-only: CNT-03, AIR-06, AIR-07.
- `engine/robots.js` parses robots.txt the way Google does (most specific user-agent group, longest match, Allow wins ties).
- `engine/compare.js` builds the side-by-side table and "how to beat them" list.
- `background.js` audits a competitor page: asks for access to that one site, opens it in a background tab, runs the
  same collector, closes the tab. If that fails it reads the competitor's HTML directly.
- `popup/` is the UI. All page text is inserted with `textContent`.

## Permissions

`activeTab`, `scripting`, `storage`. Optional host access, requested only for the competitor site the user types into
Compare. No remote code, analytics or tracking. See `store/privacy-policy.html`.

## Develop

1. `chrome://extensions` → Developer mode → Load unpacked → choose this folder.
2. Tests (from the repo root):
   ```sh
   node tests/extension/test_engine.js   # robots.txt parser, scoring, rule parity with app/seo/rules.json
   node tests/extension/e2e.js           # loads the extension in Chromium, audits fixture shops, runs a compare
   ```
3. Refresh store screenshots: `node tests/extension/e2e.js --shots extension/store/src/shots && node extension/store/src/render.js`.

## Publish

`scripts/package_extension.sh https://your-app-address` builds `dist/competitor-watch-extension-<version>.zip` with
the app address baked into `config.js`. Store listing text, permission justifications, data-use answers and images
are in `store/`.
