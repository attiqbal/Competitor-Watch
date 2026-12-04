"""Run the SEO rules on real pages: fetch, gather extra facts, score.

Public functions (see app/seo/__init__.py):
    audit_html(url, html, ...)   no network; for HTML you already have (e.g. sent by the extension)
    audit_page(url, ...)         one page, with robots.txt, redirects, canonical, links, optional speed data
    audit_site(url, ...)         home + product + collection pages, site-wide checks and one overall score
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser
import xml.etree.ElementTree as ET

import httpx

from app import config
from app.seo import rules, vitals
from app.seo.facts import PageFacts, extract, page_type_of

log = logging.getLogger(__name__)
SEVERITY_ORDER = {rules.CRITICAL: 0, rules.WARNING: 1, rules.TIP: 2, rules.INFO: 3}
SKIP_LINK_PARTS = ("/cart", "/account", "/search", "/checkout", "/password", "/policies/", "/apps/", "/cdn/")


class Site:
    """Shared per-site state: one HTTP client, robots.txt, sitemap, polite delay."""

    def __init__(self, url: str, delay: float | None = None, client: httpx.Client | None = None):
        p = urlparse(url if "://" in url else "https://" + url)
        self.base = f"{p.scheme}://{p.netloc}"
        self.delay = config.CRAWL_DELAY_SECONDS if delay is None else delay
        self.client = client or httpx.Client(
            headers={"User-Agent": config.USER_AGENT, "Accept-Language": "en-GB,en;q=0.8"},
            follow_redirects=True, timeout=20,
        )
        self._last = 0.0
        self._robots: RobotFileParser | None = None
        self._sitemap: list[str] | None = None
        self._llms: bool | None = None

    def _wait(self):
        gap = self.delay - (time.monotonic() - self._last)
        if gap > 0:
            time.sleep(gap)
        self._last = time.monotonic()

    def get(self, url: str, **kw) -> httpx.Response:
        self._wait()
        return self.client.get(url, **kw)

    def head(self, url: str) -> int:
        self._wait()
        try:
            r = self.client.head(url, follow_redirects=False)
            if r.status_code in (405, 501):
                r = self.client.get(url, follow_redirects=False)
            return r.status_code
        except httpx.HTTPError:
            return 599

    @property
    def robots(self) -> RobotFileParser:
        if self._robots is None:
            self._robots = RobotFileParser()
            try:
                r = self.get(self.base + "/robots.txt")
                self._robots.parse(r.text.splitlines() if r.status_code == 200 else [])
            except httpx.HTTPError:
                self._robots.parse([])
        return self._robots

    @property
    def sitemap(self) -> list[str]:
        """Every URL in sitemap.xml (following child sitemaps), capped at 5,000."""
        if self._sitemap is None:
            urls: list[str] = []
            try:
                todo = [self.base + "/sitemap.xml"]
                seen = set()
                while todo and len(urls) < 5000 and len(seen) < 25:
                    sm = todo.pop(0)
                    seen.add(sm)
                    r = self.get(sm)
                    if r.status_code != 200:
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
            self._wait()
            r = self.client.get("http://" + self.base[len("https://"):] + "/", follow_redirects=False)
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


def _robots_facts(f: PageFacts, robots: RobotFileParser) -> None:
    f.robots_disallows_googlebot = not robots.can_fetch("Googlebot", f.final_url)
    f.robots_blocked_ai_search = [b for b in rules.AI_SEARCH_BOTS if not robots.can_fetch(b, f.final_url)]
    f.robots_blocked_ai_training = [b for b in rules.AI_TRAINING_BOTS if not robots.can_fetch(b, f.final_url)]
    # If Googlebot itself is blocked, the AI-bot finding is noise; IDX-02 covers it.
    if f.robots_disallows_googlebot:
        f.robots_blocked_ai_search = []


def _result(f: PageFacts, extra: list[rules.Finding] | None = None) -> dict:
    findings = [x.as_dict() for x in rules.run_rules(f) + (extra or [])]
    findings.sort(key=lambda x: (SEVERITY_ORDER[x["severity"]], x["rule"]))
    return {
        "url": f.final_url,
        "requested_url": f.url,
        "type": f.page_type,
        "status": f.status,
        "score": rules.score(findings),
        "findings": findings,
        "vitals": f.vitals,
        "summary": {
            "title": f.title, "meta_description": f.meta_description, "h1": f.h1s[0] if f.h1s else None,
            "word_count": f.word_count, "images": len(f.images), "internal_links": len(f.internal_links),
            "has_product_data": bool(f.products), "is_shopify": f.is_shopify,
        },
    }


def _apply_context(f: PageFacts, context: dict) -> None:
    for key in ("competitor_descriptions", "ai_shelf_topics", "merchant_center", "vitals"):
        if context.get(key) is not None:
            setattr(f, key, context[key])


# ---------------- public ----------------

def audit_html(url: str, html: str, status: int = 200, headers: dict | None = None,
               robots_txt: str | None = None, **context) -> dict:
    """Audit HTML you already have. No network. Page-level rules only (plus robots if given)."""
    f = extract(url, url, status, html, headers)
    if robots_txt is not None:
        rp = RobotFileParser()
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


def audit_page(url: str, *, check_links: bool = True, max_links: int = 15, with_vitals: bool = False,
               site: Site | None = None, **context) -> dict:
    """Fetch and audit one page."""
    own = site is None
    site = site or Site(url)
    try:
        vit_future = None
        pool = ThreadPoolExecutor(max_workers=1) if with_vitals else None
        if pool:
            vit_future = pool.submit(vitals.fetch, url)
        f = _fetch_facts(site, url, check_links=check_links, max_links=max_links)
        sm = site.sitemap
        if sm and f.page_type in ("product", "collection"):
            f.in_sitemap = f.final_url.split("?")[0].rstrip("/") in {u.rstrip("/") for u in sm}
        if f.page_type == "home":
            f.has_llms_txt = site.has_llms_txt
            f.http_redirects_to_https = site.http_to_https()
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


def pick_pages(site: Site, max_products: int = 1, max_collections: int = 1) -> list[str]:
    urls = site.sitemap
    products = [u for u in urls if "/products/" in urlparse(u).path][:max_products]
    collections = [u for u in urls if "/collections/" in urlparse(u).path and "/products/" not in u
                   and not urlparse(u).path.rstrip("/").endswith("/all")][:max_collections]
    return [site.base + "/"] + products + collections


def audit_site(url: str, *, pages: list[str] | None = None, max_products: int = 1, max_collections: int = 1,
               check_links: bool = True, with_vitals: bool = True, delay: float | None = None, **context) -> dict:
    """Audit a store: home page, sample product and collection pages, and site-wide checks.

    Returns {url, rule_version, score, grade, category_scores, counts, pages, top_issues, vitals, rules_checked}.
    `context` may carry competitor_descriptions, ai_shelf_topics, merchant_center.
    """
    site = Site(url, delay=delay)
    try:
        targets = pages or pick_pages(site, max_products, max_collections)
        vit = {}
        pool = ThreadPoolExecutor(max_workers=2)
        if with_vitals:
            for t in targets[:2]:  # home + first product: the pages that matter most for speed
                vit[t] = pool.submit(vitals.fetch, t)
        results = []
        for t in targets:
            r = audit_page(t, check_links=check_links, site=site, **context)
            if t in vit:
                r["_facts"].vitals = vit[t].result()
                r.update(_result(r["_facts"]))
            results.append(r)
        pool.shutdown()

        facts = [r.pop("_facts") for r in results]
        for page_url, finding in rules.site_rules(facts):
            for r in results:
                if r["url"] == page_url:
                    r["findings"].append(finding.as_dict())
                    r["score"] = rules.score(r["findings"])

        all_findings = []
        seen = set()
        for r in results:
            for x in r["findings"]:
                key = (x["rule"], x["title"])
                if key not in seen:
                    seen.add(key)
                    all_findings.append({**x, "url": r["url"], "page_type": r["type"]})
        all_findings.sort(key=lambda x: (SEVERITY_ORDER[x["severity"]], x["rule"]))

        category_scores = {}
        for code, name in rules.CATEGORIES.items():
            cat = [x for x in all_findings if x["category"] == name]
            category_scores[name] = rules.score(cat)

        overall = round(sum(r["score"] for r in results) / len(results)) if results else 0
        counts = {s: sum(1 for x in all_findings if x["severity"] == s) for s in SEVERITY_ORDER}
        return {
            "url": site.base,
            "rule_version": rules.RULE_VERSION,
            "score": overall,
            "grade": grade(overall),
            "category_scores": category_scores,
            "counts": counts,
            "pages": results,
            "top_issues": [x for x in all_findings if x["severity"] in (rules.CRITICAL, rules.WARNING)][:10],
            "findings": all_findings,
            "vitals": next((r["vitals"] for r in results if r.get("vitals")), None),
            "rules_checked": len(rules.IMPLEMENTED),
        }
    finally:
        site.close()


def grade(score: int) -> str:
    return "Good" if score >= 85 else "Needs work" if score >= 60 else "Poor"
