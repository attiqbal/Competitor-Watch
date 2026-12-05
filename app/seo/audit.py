"""Run the SEO rules on real pages: fetch, gather extra facts, score.

Public functions (see app/seo/__init__.py):
    audit_html(url, html, ...)   no network; for HTML you already have (e.g. sent by the extension)
    audit_page(url, ...)         one page, with robots.txt, redirects, canonical, links, optional speed data
    audit_site(url, ...)         shops: home + product + collection pages; other sites: home + main pages
                                 (services, pricing, about...). Site-wide checks, one SEO score and one AEO score.

A page the server refuses (rate limit, bot protection, timeout) is retried with back-off and, if it still
fails, reported as "couldn't check": it is never scored as an SEO fault.
"""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

import httpx

from app import config, fetch
from app.seo.robots import GoogleRobots
from app.seo import aeo, crawl as crawler, rules, scoring, site_checks, vitals
from app.seo.facts import PageFacts, extract, page_type_of

log = logging.getLogger(__name__)
SEVERITY_ORDER = {rules.CRITICAL: 0, rules.WARNING: 1, rules.TIP: 2, rules.INFO: 3}
SKIP_LINK_PARTS = ("/cart", "/account", "/search", "/checkout", "/password", "/policies/", "/apps/", "/cdn/")
RETRY_STATUSES = (429, 503)
RETRY_LATER = 30.0       # minimum wait before one last try at refused pages; a longer Retry-After (up to 90s) is honoured
MAX_RETRY_LATER = 90.0
LINK_BUDGET = 20         # most internal links checked per site audit (each is a request; shops rate-limit hard)
BROWSER_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


class Site:
    """Shared per-site state: one HTTP client, robots.txt, sitemap, polite delay."""

    def __init__(self, url: str, delay: float | None = None, client: httpx.Client | None = None):
        p = urlparse(url if "://" in url else "https://" + url)
        self.base = f"{p.scheme}://{p.netloc}"
        self.delay = config.CRAWL_DELAY_SECONDS if delay is None else delay
        # Named bot, signed where the store owner allowed it, paced per host (app/fetch.py).
        self.client = client or fetch.make_client(accept=BROWSER_ACCEPT)
        self._robots: GoogleRobots | None = None
        self._sitemap: list[str] | None = None
        self._llms: bool | None = None
        self.robots_found: bool | None = None
        self.robots_sitemaps: list[str] = []
        self.refused = 0          # requests refused even after retries (rate limit / bot protection)
        self.throttled = False    # the site has answered 429/503 at least once: skip optional requests
        self.retry_after = 0.0    # longest Retry-After the site has sent

    def _note(self, r: httpx.Response) -> None:
        if r.status_code in RETRY_STATUSES:
            self.throttled = True
            self.retry_after = max(self.retry_after, fetch.retry_after_seconds(r))

    def get(self, url: str, retries: int = 2, **kw) -> httpx.Response:
        """GET with polite back-off: on 429/503 wait (Retry-After if given) and slow down for the rest of the crawl."""
        r = fetch.polite_get(self.client, url, retries=retries, min_gap=self.delay, **kw)
        self._note(r)
        if r.status_code in RETRY_STATUSES:
            self.refused += 1
        return r

    def _raw(self, method: str, url: str, **kw) -> httpx.Response:
        with fetch.slot(url, self.delay):
            r = self.client.request(method, url, **kw)
        fetch.record(url, r.status_code, fetch.retry_after_seconds(r))
        self._note(r)
        return r

    def head(self, url: str) -> int:
        try:
            for _attempt in range(2):
                r = self._raw("HEAD", url, follow_redirects=False)
                if r.status_code in (405, 501, 403):
                    r = self._raw("GET", url, follow_redirects=False)
                if r.status_code not in RETRY_STATUSES or fetch.cooling_down(url):
                    return r.status_code
            return r.status_code
        except httpx.HTTPError:
            return 599

    def bot_status(self, bot: str) -> int | None:
        """Status of the home page for an AI crawler's user agent (one request, no retries)."""
        ua = aeo.BOT_USER_AGENTS.get(bot)
        if not ua:
            return None
        try:
            return self._raw("GET", self.base + "/", headers={"User-Agent": ua}, follow_redirects=True).status_code
        except httpx.HTTPError:
            return None

    @property
    def robots(self) -> GoogleRobots:
        if self._robots is None:
            self._robots = GoogleRobots()
            try:
                r = self.get(self.base + "/robots.txt")
                ok = r.status_code == 200 and "<html" not in r.text[:500].lower()
                self.robots_found = ok if r.status_code not in rules.UNCHECKED_STATUSES else None
                lines = r.text.splitlines() if ok else []
                self._robots.parse(lines)
                self.robots_sitemaps = [l.split(":", 1)[1].strip() for l in lines if l.lower().startswith("sitemap:")]
            except httpx.HTTPError:
                self._robots.parse([])
        return self._robots

    @property
    def sitemap(self) -> list[str]:
        """Every URL in sitemap.xml (following child sitemaps), capped at 5,000."""
        if self._sitemap is None:
            urls: list[str] = []
            try:
                _ = self.robots  # reads Sitemap: lines from robots.txt
                todo = list(dict.fromkeys(self.robots_sitemaps + [self.base + "/sitemap.xml"]))
                seen = set()
                while todo and len(urls) < 5000 and len(seen) < 25:
                    sm = todo.pop(0)
                    seen.add(sm)
                    r = self.get(sm)
                    if r.status_code != 200:
                        if not urls and len(seen) == 1 and sm.endswith("/sitemap.xml"):
                            todo += [self.base + "/sitemap_index.xml", self.base + "/wp-sitemap.xml"]
                        continue
                    for loc in _locs(r.text):
                        if loc.endswith(".xml") or "sitemap" in urlparse(loc).path and ".xml" in loc:
                            if loc not in seen:
                                todo.append(loc)
                        else:
                            urls.append(loc)
            except httpx.HTTPError:
                pass
            self._sitemap = urls
        return self._sitemap

    @property
    def has_llms_txt(self) -> bool:
        if self._llms is None:
            try:
                r = self.get(self.base + "/llms.txt")
                self._llms = r.status_code == 200 and "<html" not in r.text[:500].lower() and len(r.text.strip()) > 0
            except httpx.HTTPError:
                self._llms = False
        return self._llms

    def http_to_https(self) -> bool | None:
        if not self.base.startswith("https://"):
            return None
        try:
            r = self._raw("GET", "http://" + self.base[len("https://"):] + "/", follow_redirects=False)
            return r.status_code in (301, 302, 307, 308) and r.headers.get("location", "").startswith("https://")
        except httpx.HTTPError:
            return None

    def close(self):
        self.client.close()


def _locs(xml_text: str) -> list[str]:
    try:
        root = ET.fromstring(xml_text.encode())
    except ET.ParseError:
        return []
    return [el.text.strip() for el in root.iter() if el.tag.endswith("loc") and el.text]


def _robots_facts(f: PageFacts, robots: GoogleRobots) -> None:
    f.robots_disallows_googlebot = not robots.can_fetch("Googlebot", f.final_url)
    f.robots_blocked_ai_search = [b for b in rules.AI_SEARCH_BOTS if not robots.can_fetch(b, f.final_url)]
    f.robots_blocked_ai_training = [b for b in rules.AI_TRAINING_BOTS if not robots.can_fetch(b, f.final_url)]
    # If Googlebot itself is blocked, the AI-bot finding is noise; IDX-02 covers it.
    if f.robots_disallows_googlebot:
        f.robots_blocked_ai_search = []
    if f.page_type == "home":
        f.bot_access = {b: robots.can_fetch(b, f.final_url) for b in {**aeo.AI_SEARCH_CRAWLERS, **aeo.AI_TRAINING_CRAWLERS}}


def _with_platform_fix(x: dict, platform: str) -> dict:
    """Show Shopify steps only on Shopify, WordPress steps only on WordPress (fix_platform), never another platform's."""
    x["fix_platform"] = rules.platform_fix(x, platform)
    if platform != "shopify":
        x["fix_shopify"] = ""
    return x


def _result(f: PageFacts, extra: list[rules.Finding] | None = None) -> dict:
    if f.status in rules.UNCHECKED_STATUSES:
        return _unchecked(f)
    if f.vitals and f.lighthouse is None:
        f.lighthouse = f.vitals.get("lighthouse")
    findings = [_with_platform_fix(x.as_dict(), f.platform) for x in rules.run_rules(f) + (extra or [])]
    findings.sort(key=lambda x: (SEVERITY_ORDER[x["severity"]], x["rule"]))
    aeo_own = [_with_platform_fix(x.as_dict(), f.platform) for x in aeo.run_aeo_rules(f)]
    aeo_findings = aeo_own + [x for x in findings if x["rule"] in aeo.SHARED_RULES]
    aeo_findings.sort(key=lambda x: (SEVERITY_ORDER[x["severity"]], x["rule"]))
    return {
        "url": f.final_url,
        "requested_url": f.url,
        "type": f.page_type,
        "status": f.status,
        "checked": True,
        "score": rules.score(findings),
        "findings": findings,
        "aeo_score": aeo.score(aeo_findings)["score"],
        "aeo_findings": aeo_findings,
        "vitals": f.vitals,
        "summary": {
            "title": f.title, "meta_description": f.meta_description, "h1": f.h1s[0] if f.h1s else None,
            "word_count": f.word_count, "images": len(f.images), "internal_links": len(f.internal_links),
            "has_product_data": bool(f.products), "is_shopify": f.is_shopify, "platform": f.platform,
            "site_kind": f.site_kind,
        },
    }


def _unchecked(f: PageFacts) -> dict:
    why = "timed out or couldn't connect" if f.status == 599 else f"answered HTTP {f.status}"
    return {
        "url": f.final_url, "requested_url": f.url, "type": f.page_type, "status": f.status, "checked": False,
        "score": None, "findings": [], "aeo_score": None, "aeo_findings": [], "vitals": None,
        "note": f"Couldn't check this page: the server {why} (rate limit or bot protection), even after retrying. "
                "It is left out of the scores.",
        "summary": {"platform": f.platform, "site_kind": f.site_kind},
    }


def _apply_context(f: PageFacts, context: dict) -> None:
    for key in ("competitor_descriptions", "ai_shelf_topics", "merchant_center", "vitals", "site_kind"):
        if context.get(key) is not None:
            setattr(f, key, context[key])


# ---------------- public ----------------

def audit_html(url: str, html: str, status: int = 200, headers: dict | None = None,
               robots_txt: str | None = None, **context) -> dict:
    """Audit HTML you already have. No network. Page-level rules only (plus robots if given)."""
    f = extract(url, url, status, html, headers)
    if robots_txt is not None:
        rp = GoogleRobots()
        rp.parse(robots_txt.splitlines())
        _robots_facts(f, rp)
    _apply_context(f, context)
    out = _result(f)
    out["rule_version"] = rules.RULE_VERSION
    return out


def _fetch_facts(site: Site, url: str, *, check_links: bool, max_links: int) -> PageFacts:
    try:
        resp = site.get(url)
    except httpx.HTTPError as exc:
        f = PageFacts(url=url, final_url=url, status=599, page_type=page_type_of(url))
        f.main_text = f"Could not load: {exc}"
        return f
    f = extract(url, str(resp.url), resp.status_code, resp.text if "html" in resp.headers.get("content-type", "html") else "", dict(resp.headers))
    f.redirect_hops = len(resp.history)
    try:
        f.response_ms = int(resp.elapsed.total_seconds() * 1000)
    except RuntimeError:
        pass
    if f.status in rules.UNCHECKED_STATUSES:
        return f
    _robots_facts(f, site.robots)
    if f.canonicals:
        c = f.canonicals[0]
        if urlparse(c).path.rstrip("/") != urlparse(f.final_url).path.rstrip("/") or urlparse(c).netloc != urlparse(f.final_url).netloc:
            code = site.head(c)
            f.canonical_status = code if code != 200 else 200
    if check_links:
        links = [l["href"] for l in f.internal_links if not any(s in l["href"] for s in SKIP_LINK_PARTS)]
        for href in links[:max_links]:
            f.link_statuses[href] = site.head(href)
    return f


def _site_facts(site: Site, f: PageFacts, *, check_bots: bool) -> None:
    """Facts that need extra requests: sitemap membership, and site-wide checks on the home page."""
    if f.status in rules.UNCHECKED_STATUSES:
        return
    sm = site.sitemap
    if sm and f.page_type in ("product", "collection"):
        f.in_sitemap = f.final_url.split("?")[0].rstrip("/") in {u.rstrip("/") for u in sm}
    if f.page_type == "home":
        f.has_llms_txt = site.has_llms_txt
        f.http_redirects_to_https = site.http_to_https()
        f.has_robots_txt = site.robots_found
        f.has_sitemap = bool(sm) or bool(site.robots_sitemaps) if site.robots_found is not None or sm else None
        if check_bots and f.status == 200:
            for bot in aeo.BOT_USER_AGENTS:
                if f.bot_access.get(bot, True):
                    code = site.bot_status(bot)
                    if code is not None:
                        f.bot_fetch[bot] = code


def audit_page(url: str, *, check_links: bool = True, max_links: int = 15, with_vitals: bool = False,
               check_bots: bool = False, site: Site | None = None, key_page: bool = False, **context) -> dict:
    """Fetch and audit one page."""
    own = site is None
    site = site or Site(url)
    try:
        vit_future = None
        pool = ThreadPoolExecutor(max_workers=1) if with_vitals else None
        if pool:
            vit_future = pool.submit(vitals.fetch, url)
        f = _fetch_facts(site, url, check_links=check_links, max_links=max_links)
        f.key_page = key_page
        _settle_type(f, context.get("site_kind"))
        _site_facts(site, f, check_bots=check_bots)
        if vit_future:
            f.vitals = vit_future.result()
            pool.shutdown()
        _apply_context(f, context)
        out = _result(f)
        out["rule_version"] = rules.RULE_VERSION
        out["_facts"] = f
        return out
    finally:
        if own:
            site.close()


def _borrowed_page(site: Site, url: str, got: dict, *, key_page: bool = False, **context) -> dict:
    """Audit a page from HTML that DataForSEO's crawler fetched for us (the store refused ours).
    Page rules run on that HTML; response-header checks (X-Robots-Tag) can't, because the headers were theirs."""
    f = extract(url, url, got.get("status") or 200, got["html"], {})
    f.key_page = key_page
    _robots_facts(f, site.robots)
    _settle_type(f, context.get("site_kind"))
    _site_facts(site, f, check_bots=False)
    _apply_context(f, context)
    out = _result(f)
    out["rule_version"] = rules.RULE_VERSION
    out["_facts"] = f
    out["source"] = got.get("source")
    out["note"] = got.get("label")
    return out


def _fallback(site: Site, url: str) -> dict | None:
    try:
        from app.intel import onpage
    except Exception:  # noqa: BLE001
        return None
    return onpage.fetch_html(url, robots=site.robots)


def _fallback_on() -> bool:
    try:
        from app.intel import onpage
    except Exception:  # noqa: BLE001
        return False
    return onpage.available()


SHOP_URL = re.compile(r"/(products?|collections?|product-category|shop)/", re.I)


def _settle_type(f: PageFacts, kind: str | None) -> None:
    """On a site that isn't an online shop, a pricing or plans page with Product data is still a main page,
    not a product page: shipping, barcodes and product-description rules don't apply to it."""
    if kind:
        f.site_kind = kind
    if kind == "site" and f.page_type in ("product", "collection") and not SHOP_URL.search(urlparse(f.final_url).path + "/"):
        f.page_type = "other"
        f.key_page = True


def _check_links(site: Site, checked: list[tuple[dict, PageFacts]], max_per_page: int) -> list[tuple[dict, PageFacts]]:
    """Check internal links after every page has been read, within one budget, and stop if the site starts
    rate-limiting (a refused link isn't broken; spending requests on links costs us the pages themselves)."""
    cache: dict[str, int] = {}
    budget = LINK_BUDGET
    touched = []
    for r, f in checked:
        links = [l["href"] for l in f.internal_links if not any(s in l["href"] for s in SKIP_LINK_PARTS)][:max_per_page]
        for href in links:
            if href not in cache:
                if budget <= 0 or site.throttled:
                    break
                budget -= 1
                cache[href] = site.head(href)
            f.link_statuses[href] = cache[href]
        if f.link_statuses:
            touched.append((r, f))
    return touched


# ---------------- choosing pages ----------------

SHOP_PATH = re.compile(r"/(products?|shop|store|collections?|product-category)/", re.I)
SKIP_PAGE = re.compile(
    r"/(cart|checkout|account|login|log-in|signin|sign-in|signup|sign-up|register|wp-admin|wp-login|feed|tag|tags|author|"
    r"category/uncategorized|search|privacy|cookie|cookies|terms|legal|gdpr|sitemap|cdn-cgi|wp-json)(/|$)|\.(pdf|jpe?g|png|gif|webp|svg|xml|zip)$|[?&](page|p)=", re.I)
KEY_PAGE_WORDS = [  # (weight, words) -- which pages matter most for a business that isn't an online shop
    (10, ("pricing", "prices", "plans", "fees", "packages", "membership")),
    (9, ("services", "service", "what-we-do", "solutions", "treatments")),
    (8, ("courses", "course", "classes", "tests", "exams", "programmes", "programs", "features", "products", "menu")),
    (7, ("about", "about-us", "our-story", "who-we-are", "how-it-works")),
    (6, ("faq", "faqs", "help", "support")),
    (5, ("contact", "contact-us", "book", "booking", "locations", "areas")),
]


def is_shop(site: Site, home: PageFacts) -> bool:
    """Does this site sell products online (so product and collection pages are the ones to audit)?"""
    if home.platform in ("shopify", "woocommerce") or home.products:
        return True
    product_urls = [u for u in site.sitemap if "/products/" in urlparse(u).path or "/product/" in urlparse(u).path]
    if product_urls:
        return True
    return any("Product" in t for t in home.json_ld_types) and any(SHOP_PATH.search(l["href"]) for l in home.internal_links)


def pick_pages(site: Site, max_products: int = 1, max_collections: int = 1) -> list[str]:
    urls = site.sitemap
    products = [u for u in urls if "/products/" in urlparse(u).path][:max_products]
    collections = [u for u in urls if "/collections/" in urlparse(u).path and "/products/" not in u
                   and not urlparse(u).path.rstrip("/").endswith(("/all", "/frontpage"))][:max_collections]  # Shopify defaults
    if not products:
        products = [u for u in urls if "/product/" in urlparse(u).path][:max_products]
    if not collections:
        collections = [u for u in urls if "/product-category/" in urlparse(u).path][:max_collections]
    return [site.base + "/"] + products + collections


def pick_key_pages(site: Site, home: PageFacts, max_pages: int = 5) -> list[str]:
    """Main pages of a non-shop site: menu links first (what the owner thinks matters), then the sitemap.
    Picks the best page for each kind (pricing, services, courses, about, FAQ, contact) and one article."""
    host = urlparse(site.base).netloc.lower().removeprefix("www.")
    menu = [l["href"] for l in home.internal_links]
    candidates = list(dict.fromkeys(menu + site.sitemap[:500]))
    scored = []
    for i, u in enumerate(candidates):
        p = urlparse(u)
        if p.netloc.lower().removeprefix("www.") != host or SKIP_PAGE.search(u) or p.path.rstrip("/") in ("", "/") or p.fragment:
            continue
        parts = [x for x in p.path.lower().strip("/").split("/") if x]
        if len(parts) > 2:
            continue
        best = 0
        for weight, words in KEY_PAGE_WORDS:
            if any(w == part or part.startswith(w + "-") or part.endswith("-" + w) for part in parts for w in words):
                best = max(best, weight)
        in_menu = u in menu
        if best or (in_menu and len(parts) == 1):
            scored.append((best + (2 if in_menu else 0), -i, u, best))
    scored.sort(reverse=True)
    chosen, kinds = [], set()
    for _s, _i, u, kind in scored:
        if kind in kinds and kind:
            continue
        kinds.add(kind)
        chosen.append(u)
        if len(chosen) >= max_pages - 1:
            break
    article = next((u for u in site.sitemap if ARTICLE_LIKE.search(urlparse(u).path) and u not in chosen), None)
    if article:
        chosen.append(article)
    return [site.base + "/"] + chosen[:max_pages]


ARTICLE_LIKE = re.compile(r"/(blog|news|guides?|articles?|posts?|insights|resources|learn)/[^/]+/?$", re.I)


def audit_site(url: str, *, pages: list[str] | None = None, max_products: int = 1, max_collections: int = 1,
               max_pages: int = 5, check_links: bool = True, with_vitals: bool = True, check_bots: bool = False,
               delay: float | None = None, crawl: bool = False, max_crawl_pages: int | None = None,
               crawl_seconds: float = 900, run_site_checks: bool = True, with_backlinks: bool = False, **context) -> dict:
    """Audit a site: home page, then either sample product and collection pages (shops) or the main pages
    (services, pricing, courses, about, contact and one article) for other businesses.

    crawl=True adds a full-site crawl (app/seo/crawl.py, capped by max_crawl_pages / SEO_CRAWL_MAX_PAGES and crawl_seconds).
    run_site_checks adds certificate, www, soft-404, robots.txt/sitemap, e-mail DNS and domain-age checks.
    Backlinks come from context["backlinks"] (the competitor report already fetched them) or, with with_backlinks, one
    DataForSEO call.

    Returns {url, rule_version, site_kind, platform, score, grade, partial, coverage, category_scores, counts, pages,
    crawl, site_checks, backlinks, top_issues, findings, aeo, vitals, lighthouse, rules_checked, unchecked_pages}.
    `context` may carry competitor_descriptions, ai_shelf_topics, merchant_center, backlinks, competitor_refdomains.
    """
    site = Site(url, delay=delay)
    try:
        home_url = site.base + "/"
        home_facts = _fetch_facts(site, home_url, check_links=False, max_links=0)
        home_source = None
        moved = urlparse(home_facts.final_url)
        if home_facts.status == 200 and moved.netloc and (moved.scheme, moved.netloc.lower()) != tuple(urlparse(site.base)[:2]) \
                and moved.netloc.lower().removeprefix("www.") == urlparse(site.base).netloc.lower().removeprefix("www."):
            # example.com redirects to www.example.com (or http to https): audit the address the site actually uses,
            # so the crawl, sitemap and www check work on the main host, not the one that was typed.
            site.base = f"{moved.scheme}://{moved.netloc}"
            home_url = site.base + "/"
            home_facts.url = home_url
        if home_facts.status in RETRY_STATUSES and _fallback_on():
            # The home page decides what kind of site this is and which pages to check: get it now.
            got = _fallback(site, home_url)
            if got:
                home_facts = extract(home_url, home_url, got.get("status") or 200, got["html"], {})
                _robots_facts(home_facts, site.robots)
                home_source = got
        kind = context.pop("site_kind", None) or ("shop" if is_shop(site, home_facts) else "site")
        if pages:
            targets = pages
        elif kind == "shop":
            targets = pick_pages(site, max_products, max_collections)
        else:
            targets = pick_key_pages(site, home_facts, max_pages=max_pages)
        key_pages = set(targets[1:]) if kind == "site" and not pages else set()

        vit = {}
        speed_how: dict[str, str] = {}
        pool = ThreadPoolExecutor(max_workers=2)
        if with_vitals:
            for t in targets[:2]:  # home + first product/main page: the pages that matter most for speed
                vit[t] = pool.submit(vitals.measure, t, local=False)
        results = []
        for t in targets:
            if t == home_url and home_facts is not None:
                f = home_facts
                home_facts = None
                f.site_kind = kind
                _settle_type(f, kind)
                _site_facts(site, f, check_bots=check_bots)
                _apply_context(f, context)
                r = _result(f)
                r["_facts"] = f
                if home_source:
                    r["source"], r["note"] = home_source.get("source"), home_source.get("label")
            else:
                r = audit_page(t, check_links=False, site=site, key_page=t in key_pages, site_kind=kind, **context)
            if t in vit and r.get("checked"):
                r["_facts"].vitals, speed_how[t] = vit[t].result()
                r.update(_result(r["_facts"]))
            results.append(r)
        pool.shutdown(wait=False, cancel_futures=True)

        # Pages the site refused with a rate limit: read them through DataForSEO's crawler when we have live
        # DataForSEO access (labelled in the report), otherwise one more try of our own after a pause.
        refused = [i for i, r in enumerate(results) if not r.get("checked") and r["status"] in RETRY_STATUSES]
        if refused and _fallback_on():
            for i in refused:
                t = results[i]["requested_url"]
                got = _fallback(site, t)
                if got:
                    results[i] = _borrowed_page(site, t, got, key_page=t in key_pages, site_kind=kind, **context)
                    if t in vit and not vit[t].cancelled():  # Google's speed data doesn't depend on our crawler
                        try:
                            results[i]["_facts"].vitals, speed_how[t] = vit[t].result()
                            results[i].update(_result(results[i]["_facts"]))
                        except Exception:  # noqa: BLE001
                            pass
        elif refused:
            refused = [i for i in refused if not fetch.cooling_down(results[i]["requested_url"])]  # not asked again yet
        if refused and not _fallback_on():
            time.sleep(min(MAX_RETRY_LATER, max(RETRY_LATER, site.retry_after)) if RETRY_LATER else 0)
            site.throttled = False
            for i in refused:
                t = results[i]["requested_url"]
                results[i] = audit_page(t, check_links=False, site=site, key_page=t in key_pages, site_kind=kind, **context)

        # A shop whose sample product page was refused: try up to two other products from the sitemap, so
        # product checks (Product data, prices) aren't silently missing from the score.
        if kind == "shop" and not pages and not any(r.get("checked") and r["type"] == "product" for r in results):
            tried = {r["requested_url"] for r in results}
            spare = [u for u in site.sitemap if ("/products/" in u or "/product/" in u) and u not in tried][:2]
            for u in spare:
                r = audit_page(u, check_links=False, site=site, site_kind=kind, **context)
                if not r.get("checked") and r["status"] in RETRY_STATUSES and _fallback_on():
                    got = _fallback(site, u)
                    if got:
                        r = _borrowed_page(site, u, got, site_kind=kind, **context)
                results.append(r)
                if r.get("checked"):
                    break

        facts = [r.pop("_facts") for r in results]
        checked = [(r, f) for r, f in zip(results, facts) if r.get("checked")]
        platform = next((f.platform for f in facts if f.status == 200), "other")

        # Google's PageSpeed couldn't measure: run Lighthouse here, one page at a time and before the crawl starts,
        # so nothing else competes for the machine while it simulates a phone.
        if with_vitals and vitals.lighthouse_cmd() is not None:
            for r, f in checked:
                if r["requested_url"] in vit and f.vitals is None and config.env("SEO_OUTSIDE_CHECKS", "1") != "0":
                    got = vitals.run_local_lighthouse(r["requested_url"])
                    if got:
                        f.vitals, speed_how[r["requested_url"]] = got, "Lighthouse on this machine"
                        f.lighthouse = None
                        r.update(_result(f))

        # Full-site crawl: every page found by links and the sitemap, through every page rule.
        crawl_res = None
        crawled_extra: list[PageFacts] = []
        if crawl:
            crawl_res = crawler.crawl(site, max_pages=max_crawl_pages, seconds=crawl_seconds,
                                      known={r["requested_url"]: f for r, f in checked})
            sample_urls = {crawler.normalise(f.final_url) for _r, f in checked} | {crawler.normalise(r["requested_url"]) for r, _f in checked}
            for node in crawl_res.pages:
                if crawler.normalise(node.url) in sample_urls or crawler.normalise(node.facts.final_url) in sample_urls:
                    continue
                f = node.facts
                _robots_facts(f, site.robots)
                _settle_type(f, kind)
                f.platform = platform if f.platform == "other" else f.platform
                if site.sitemap:
                    f.in_sitemap = node.in_sitemap if f.page_type in ("product", "collection") else None
                crawled_extra.append(f)
            # every internal link's status is now known from the crawl
            for f in [f for _r, f in checked] + crawled_extra:
                for l in f.internal_links:
                    n = crawl_res.nodes.get(crawler.normalise(l["href"]))
                    if n is not None and n.status not in (None, 0) and not n.refused:
                        f.link_statuses[l["href"]] = 301 if n.hops else n.status
            for r, f in checked:
                r.update(_result(f))
        elif check_links:
            for r, f in _check_links(site, checked, max_per_page=10):
                r.update(_result(f))
        for r, f in zip(results, facts):
            r.setdefault("summary", {})["platform"] = platform
        for page_url, finding in rules.site_rules([f for _r, f in checked] + crawled_extra):
            for r, f in checked:
                if r["url"] == page_url:
                    r["findings"].append(_with_platform_fix(finding.as_dict(), f.platform))
                    r["score"] = rules.score(r["findings"])
        extra_results = []
        site_dupes = {}
        for page_url, finding in rules.site_rules([f for _r, f in checked] + crawled_extra):
            site_dupes.setdefault(page_url, []).append(_with_platform_fix(finding.as_dict(), platform))
        sample_set = {r["url"] for r, _f in checked}
        for f in crawled_extra:
            r = _result(f)
            if f.final_url in site_dupes and f.final_url not in sample_set:
                r["findings"] += site_dupes[f.final_url]
                r["score"] = rules.score(r["findings"])
            extra_results.append(r)

        # Site-wide checks (certificate, www, soft 404s, robots.txt, sitemap, e-mail DNS, domain age) and authority
        site_facts = site_checks.gather(site, home_url) if run_site_checks else None
        site_level = [x.as_dict() for x in site_checks.findings(site_facts)] if site_facts else []
        resources = None
        if crawl_res is not None:
            brand = next((f.site_name for _r, f in checked if f.site_name), "") or ""
            site_level += [x.as_dict() for x in crawler.findings(crawl_res, brand)]
            resources = crawler.check_resources(site, [f for _r, f in checked] + crawled_extra)
            site_level += [x.as_dict() for x in crawler.resource_findings(resources)]
        backlinks = context.get("backlinks")
        backlinks_reason = ""
        if backlinks is None and with_backlinks:
            backlinks, backlinks_reason = _fetch_backlinks(site.base)
        elif backlinks is None:
            backlinks_reason = "backlink lookup wasn't requested for this audit"
        site_level += [x.as_dict() for x in scoring.authority_findings(backlinks, context.get("competitor_refdomains"))]
        site_level = [_with_platform_fix(x, platform) for x in site_level]

        page_rows = [(r["url"], r["type"], r["findings"]) for r, _f in checked] + [(r["url"], r["type"], r["findings"]) for r in extra_results]
        all_findings = scoring.aggregate(page_rows, site_level)
        pages_checked = len(page_rows)

        speed = next((r["vitals"] for r, _f in checked if r.get("vitals")), None)
        has_lh = any((r.get("vitals") or {}).get("lighthouse") for r, _f in checked)
        measured = set(scoring.WEIGHTS) - {"Speed"} - {"Authority"}
        if has_lh or speed:
            measured.add("Speed")
        if backlinks is not None or (site_facts or {}).get("domain_age"):
            measured.add("Authority")
        if kind == "site":
            measured.discard("Ecommerce")
        cats_all = scoring.category_scores(all_findings, pages_checked, measured)
        category_scores = {c: s for c, s in cats_all.items() if s is not None and (scoring.WEIGHTS[c] or c == "AI readiness")}
        overall = scoring.site_score(cats_all, kind) if checked else 0
        counts = {s: sum(1 for x in all_findings if x["severity"] == s) for s in SEVERITY_ORDER}
        unchecked = [{"url": r["url"], "status": r["status"], "type": r["type"], "note": r.get("note")} for r in results if not r.get("checked")]
        missing_types = sorted({u["type"] for u in unchecked} - {r["type"] for r, _f in checked})
        crawl_summary = crawl_res.summary() if crawl_res else None
        links_checked = "all" if crawl_res is not None and crawl_res.finished else (
            f"{crawl_summary['pages_crawled']} crawled pages" if crawl_res else f"up to {LINK_BUDGET} links" if check_links else "none")
        cov = scoring.coverage(kind=kind, crawl=crawl_summary, sample_pages=len(checked), refused_pages=len(unchecked),
                               speed=speed, speed_reason=next(iter(speed_how.values()), "" if with_vitals else "speed test was off"),
                               lighthouse=has_lh, site_facts=site_facts, backlinks_measured=backlinks is not None,
                               backlinks_reason=backlinks_reason, links_checked=links_checked)
        partial = bool(missing_types) or not checked
        # a crawl that read under a quarter of the pages it found can't support a grade word like "Good"
        basis = None
        if crawl_summary and not crawl_summary["finished"] and crawl_summary["html_pages"] < 0.25 * max(1, crawl_summary["discovered"]):
            basis = (f"Based on {crawl_summary['html_pages']} of {crawl_summary['discovered']} pages found "
                     f"(stopped because {crawl_summary['stopped_because']}). Treat it as provisional.")
        return {
            "url": site.base,
            "rule_version": rules.RULE_VERSION,
            "site_kind": kind,
            "platform": platform,
            "score": overall,
            "grade": "Provisional" if basis else grade(overall),
            "score_basis": basis,
            # partial: a kind of page (e.g. every product page) couldn't be read, so its checks aren't in the score
            "partial": partial,
            # coverage: every area and whether it was measured; the score is built only from measured areas
            "score_complete": cov["complete"] and not partial,
            "coverage": cov,
            "missing_page_types": missing_types,
            "category_scores": category_scores,
            "counts": counts,
            "pages": results + extra_results,
            "pages_checked": pages_checked,
            "crawl": crawl_summary,
            "site_checks": _public_site_facts(site_facts),
            "resources": resources,
            "backlinks": backlinks,
            "top_issues": [x for x in all_findings if x["severity"] in (rules.CRITICAL, rules.WARNING)][:15],
            "findings": all_findings,
            "aeo": aeo.summarise([r for r, _f in checked], [f for _r, f in checked]),
            "vitals": speed,
            "lighthouse": next(((r.get("vitals") or {}).get("lighthouse") for r, _f in checked if (r.get("vitals") or {}).get("lighthouse")), None),
            "rules_checked": len(rules.IMPLEMENTED) + len(SITE_RULES),
            "unchecked_pages": unchecked,
            # pages the site refused that DataForSEO's crawler read for us; their checks are in the score
            "borrowed_pages": [{"url": r["url"], "type": r["type"], "source": r.get("source")}
                               for r in results if r.get("checked") and r.get("source")],
            "checked": bool(checked),
        }
    finally:
        site.close()


# Site-wide rule ids (app/seo/site_checks.py, app/seo/crawl.py, app/seo/scoring.py), on top of the page rules
SITE_RULES = ["IDX-15", "IDX-16", "IDX-17", "IDX-18", "SEC-04", "SEC-05", "SEC-06", "TEC-21", "OFF-01", "OFF-02",
              "CRL-02", "CRL-03", "CRL-04", "CRL-05", "CRL-06", "CRL-07", "CRL-08", "CRL-09", "CRL-10", "CRL-11", "CRL-12",
              "CRL-13", "IMG-07", "TEC-22", "LNK-09"]


def _public_site_facts(sf: dict | None) -> dict | None:
    if not sf:
        return None
    return {k: v for k, v in sf.items() if k != "base"}


def _fetch_backlinks(base: str) -> tuple[dict | None, str]:
    try:
        from app.intel import dataforseo
    except Exception:  # noqa: BLE001
        return None, "DataForSEO client unavailable"
    if not dataforseo.enabled() or dataforseo.mode() != "live":
        return None, "DataForSEO isn't connected in live mode"
    try:
        return dataforseo.backlinks(urlparse(base).netloc.removeprefix("www.")), ""
    except Exception as exc:  # noqa: BLE001
        return None, f"DataForSEO backlinks call failed ({type(exc).__name__})"


def grade(score: int) -> str:
    return "Good" if score >= 85 else "Needs work" if score >= 60 else "Poor"
