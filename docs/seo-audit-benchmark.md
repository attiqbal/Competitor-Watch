# SEO audit benchmark (December 2026)

Why this exists: Atif's other SEO tools scored mocktestroom.com 92 while our app said 100. Our audit only read
5 sample pages, skipped speed when there was no PageSpeed key, and had no crawl, security, accessibility or
authority checks, so "100" meant "nothing wrong in what we looked at", not "nothing wrong".

This file lists every check the leading tools run, whether we run it now, and what we still don't measure.
Rule IDs refer to `app/seo/rules.py`, `app/seo/checks.py`, `app/seo/crawl.py`, `app/seo/site_checks.py` and
`app/seo/scoring.py` (catalogue: `GET /api/seo/rules`). Rule version 2026.12.4.

Tools compared: Semrush Site Audit (issue list in its knowledge base), Ahrefs Site Audit, Screaming Frog,
Sitebulb, Lighthouse/PageSpeed Insights (SEO, accessibility, best-practices and performance categories),
SEOptimer, Seobility, Ubersuggest, and Google Search Essentials.

## What changed

| Before | Now |
| --- | --- |
| 5 sample pages | Full crawl of your own site: links, hreflang and sitemap, up to 200 pages by default (`SEO_CRAWL_MAX_PAGES`) and 15 minutes; every page runs every page check |
| Speed silently skipped without a PageSpeed key | PageSpeed with all four Lighthouse categories; local Lighthouse fallback; otherwise "Speed: not measured" in the coverage and left out of the score |
| Score = average of page scores, capped deductions | Category scores weighted by how many pages each issue affects; site score from measured categories only; coverage list next to it |
| 67 rules | 99 page rules + 25 site-wide rules = 124 checks |

## Check-by-check

Legend: **Yes** = we run it. **Partly** = we run a narrower version (says how). **No** = not measured, with why.

### Crawling, indexing and redirects

| Check (tools that run it) | Us |
| --- | --- |
| 4xx / 5xx pages (all) | Yes, CRL-02 across the crawl; IDX-03 per page |
| Broken internal links (all) | Yes, LNK-01 on every crawled page (statuses from the crawl) |
| Redirect chains and loops (all) | Yes, CRL-03, IDX-07 |
| Temporary 302/307 redirects (Semrush, Ahrefs, SF) | Yes, CRL-03 |
| Internal links to redirects (Ahrefs, SF) | Yes, LNK-04 |
| HTTP → HTTPS redirect (all) | Yes, IDX-07 |
| www / non-www resolve (Semrush) | Yes, IDX-15 |
| Soft 404 / missing pages answering 200 (Sitebulb, SF) | Yes, IDX-03 per page and IDX-16 made-up-URL probe |
| noindex, X-Robots-Tag noindex (all) | Yes, IDX-01 |
| Blocked by robots.txt (all) | Yes, IDX-02, CRL-08 (linked pages blocked) |
| robots.txt missing / format errors (Semrush, LH) | Yes, TEC-08, IDX-17 |
| Sitemap missing / not in robots.txt / XML errors / too large / http URLs (Semrush, Ahrefs) | Yes, IDX-14, IDX-17, IDX-18 |
| Sitemap lists redirects, errors, noindex or non-canonical pages (Ahrefs, Semrush, SF) | Yes, CRL-07 |
| Page missing from sitemap (Ahrefs, SF) | Yes for products/collections (IDX-08) |
| Orphan pages (Semrush, Ahrefs, SF, Sitebulb) | Yes, CRL-04, only when the crawl finished (otherwise we can't know) |
| Click depth > 3 (Semrush, Sitebulb) | Yes, CRL-05 |
| Pages with one incoming internal link (Semrush, Ahrefs) | Yes, CRL-06 |
| Canonical missing / multiple / broken / elsewhere / in body (all) | Yes, IDX-04, IDX-05, IDX-06 |
| Meta refresh (Semrush, Ahrefs) | Yes, TEC-11 |
| hreflang values, return links, x-default, to broken pages (Semrush, Ahrefs, SF, LH) | Yes, IDX-09, CRL-12 |
| Filtered/parameter URLs indexable (SF, Sitebulb) | Yes, IDX-12 |
| Uncrawlable links (LH crawlable-anchors) | Yes, IDX-13 |
| Internal nofollow links (Semrush, Ahrefs) | Yes, LNK-06 |
| Links to http:// pages from https (Semrush) | Yes, LNK-07 |
| Too many links on a page (Semrush) | Yes, LNK-08 |
| URL hygiene: underscores, capitals, length, parameters (Semrush, SF, Sitebulb) | Yes, CRL-01 |
| AMP errors (Semrush) | No: few sites still use AMP, so it is not checked |
| JavaScript-rendered crawl of every page (SF, Sitebulb) | Partly: we read the HTML Google gets first (TEC-05, AIR-08 in the extension); Lighthouse renders the speed-tested pages |

### Content

| Check | Us |
| --- | --- |
| Title missing / length / duplicate / multiple (all) | Yes, CNT-01, CNT-02, CNT-03, TEC-20 |
| Meta description missing / length / duplicate / multiple (all) | Yes, CNT-05, CNT-06, TEC-20 |
| H1 missing / multiple / same as title (all) | Yes, CNT-07, CNT-12 |
| Heading order (Sitebulb, LH a11y) | Yes, CNT-08 |
| Thin content / low word count (all) | Yes, CNT-09 |
| Exact duplicate pages (all) | Yes, CRL-09 |
| Near-duplicate pages (Ahrefs, SF, Sitebulb) | Yes, CRL-10 (85% shared 5-word phrases) |
| Keyword cannibalisation (Semrush Position Tracking, Ahrefs) | Yes, CRL-11: pages whose address and title target the same topic once modifiers (practice, mock, online, free, years...) are removed. Labelled "confirm in Search Console" |
| Copied manufacturer descriptions (ours) | Yes, CNT-10 |
| Language attribute (Semrush, SEOptimer) | Yes, CNT-11 |
| Low text-to-HTML ratio (Semrush) | Yes, TEC-14 |
| Readability (Seobility) | Partly: extension only |
| Keyword consistency (SEOptimer) | No: keyword targeting is covered by the report's rankings and opportunities, not the audit |

### Speed and mobile

| Check | Us |
| --- | --- |
| Core Web Vitals LCP, INP, CLS (LH, SEOptimer, Semrush) | Yes, TEC-02, TEC-03 (real-visitor data when Google has it, else lab) |
| Lighthouse performance score, FCP, TBT, Speed Index (LH, SEOptimer) | Yes, SPD-01 |
| Lighthouse opportunities: render-blocking, unused JS/CSS, image formats, compression, caching (LH) | Yes, SPD-02 |
| Server response time (Semrush "slow load", LH) | Yes, TEC-16 (our crawler's measurement) |
| Compression off (Semrush, SEOptimer) | Yes, TEC-15 |
| HTTP/2 (SEOptimer) | Yes, TEC-21 |
| Render-blocking files, too many JS/CSS files (Semrush, Sitebulb) | Yes, TEC-17 |
| Uncached JS/CSS (Semrush) | Yes, TEC-22 |
| HTML too large (Semrush, Ahrefs) | Yes, TEC-04 |
| Large images, modern formats (all) | Yes, IMG-07 (file size), IMG-03 (PageSpeed) |
| Viewport missing / no width (all) | Yes, TEC-01, TEC-18 |
| Tap targets, font sizes, contrast (LH, SEOptimer) | Yes when Lighthouse runs (SPD-03); otherwise listed as not measured |

### Security and technical

| Check | Us |
| --- | --- |
| HTTPS, mixed content (all) | Yes, TEC-07, IDX-10 |
| Certificate invalid / expiring (Semrush) | Yes, SEC-04 |
| Old TLS versions (Semrush, SSL Labs) | Yes, SEC-05 (when this machine's OpenSSL can test it) |
| Security headers HSTS, X-Content-Type-Options, X-Frame-Options/CSP, Referrer-Policy (Sitebulb, LH best practices) | Yes, SEC-01 |
| Server version disclosed (Sitebulb) | Yes, SEC-02 |
| E-mail shown in plain text (SEOptimer) | Yes, SEC-03 |
| SPF / DMARC (SEOptimer) | Yes, SEC-06 |
| Doctype, charset (Semrush) | Yes, TEC-09, TEC-10 |
| Frames, Flash/plugins, deprecated tags (Semrush, SEOptimer) | Yes, TEC-12, TEC-13 |
| Broken internal images, JS, CSS (Semrush, Ahrefs) | Yes, CRL-13 |
| Analytics installed (SEOptimer) | Yes, TEC-19 |
| Favicon (SEOptimer) | Yes, TEC-06 |
| JavaScript console errors (SEOptimer, LH) | Yes when Lighthouse runs (SPD-03 best practices) |

### Structured data, social, accessibility

| Check | Us |
| --- | --- |
| Invalid JSON-LD (all) | Yes, ECO-10 |
| Required and recommended fields per rich-result type: Product, Offer, Review, AggregateRating, Breadcrumb, FAQ, Article, Organization, LocalBusiness, Event, Course, SoftwareApplication, Video, Recipe, JobPosting (Semrush, Ahrefs, Sitebulb) | Yes, SCH-01, SCH-02 |
| Product/merchant fields, price mismatch, ratings, shipping/returns (ours) | Yes, ECO-01 to ECO-12 |
| LocalBusiness data when an address is shown (SEOptimer local) | Yes, SCH-03 |
| Open Graph, Twitter cards, og:url (Ahrefs, SEOptimer) | Yes, SOC-01 to SOC-04 |
| Image alt text (all) | Yes, IMG-01, IMG-02, IMG-06 |
| Form labels, button and link names, iframe titles, zoom disabled, duplicate ids, tabindex (LH a11y, Sitebulb) | Yes, ACC-01 to ACC-05 |
| Full WCAG audit, colour contrast (LH, Sitebulb) | When Lighthouse runs, SPD-03 lists every failed accessibility audit |

### Authority and off-page

| Check | Us |
| --- | --- |
| Referring domains vs competitors (SEOptimer, Semrush, Ahrefs) | Yes, OFF-02 (needs DataForSEO live; otherwise "not measured") |
| Domain age (handover finding) | Yes, OFF-01 from RDAP (free). Worded honestly: Google says age itself isn't a factor |
| Social profiles linked (SEOptimer) | Yes, AIR-05 (sameAs) |
| Toxic / spam backlinks (Semrush) | No: needs a paid backlink list per link |
| Google Business Profile and reviews (SEOptimer local) | No: needs Google's Business Profile API and the owner's sign-in |

### Not measured by design

- Google's own index status and real search queries: only Search Console knows. Listed under "out of scope" in
  every audit.
- Pages behind logins or reachable only through site search.

## Score and coverage

- Every finding is merged across pages ("on 37 of 140 pages") and costs more the more of the site it affects.
- Categories that couldn't be measured (speed without PageSpeed or Lighthouse, authority without backlink data)
  are left out of the score and named in the coverage list, with how to turn them on.
- The report's ring says "Partial" whenever coverage is incomplete, and the coverage list sits under it.
- AI readiness has weight 0 in the SEO score because it has its own AI-search score.

## Validation

See the PR description for the live runs on mocktestroom.com, teamsupply.uk and wavesstudios.com, and the
comparison with the 92 from Atif's other tool.
