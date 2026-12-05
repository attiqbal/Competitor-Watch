"""Reads competitor pages directly and pulls out the fields we track.

We read the public HTML of the home page and of product pages found in the
store's sitemap.xml. We do not use Shopify's /products.json feed.
We respect robots.txt, name our bot, and pace and back off per host (app/fetch.py).
A page the store still refuses (rate limit) can be read through DataForSEO's crawler instead
(app/intel/onpage.py); such pages carry snapshot["source"] = "dataforseo_onpage".
"""

from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ET
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from app import config, fetch
from app.intel import onpage
from app.intel.tracking import page_extras

log = logging.getLogger(__name__)


def normalise_url(url: str) -> str:
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    parsed = urlparse(url)
    if not parsed.netloc or "." not in parsed.netloc and "localhost" not in parsed.netloc and "127.0.0.1" not in parsed.netloc:
        raise ValueError("That doesn't look like a website address.")
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def domain_of(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


class Fetcher:
    """Polite HTTP client for one site: robots.txt, per-host pacing and back-off (see app/fetch.py)."""

    def __init__(self, base_url: str, delay: float | None = None):
        self.base_url = base_url
        self.delay = config.CRAWL_DELAY_SECONDS if delay is None else delay
        self.client = fetch.make_client()
        self.refused = 0          # pages the site refused (429/503) even after backing off
        self.last_status: int | None = None
        self.robots = RobotFileParser()
        try:
            r = self._get(urljoin(base_url, "/robots.txt"))
            self.robots.parse(r.text.splitlines() if r.status_code == 200 else [])
        except httpx.HTTPError:
            self.robots.parse([])

    def _get(self, url: str) -> httpx.Response:
        return fetch.polite_get(self.client, url, min_gap=self.delay)

    def get(self, url: str) -> httpx.Response | None:
        self.last_status = None
        if not self.robots.can_fetch(config.USER_AGENT, url):
            log.info("robots.txt disallows %s", url)
            return None
        resp = self._get(url)
        self.last_status = resp.status_code
        if resp.status_code in fetch.REFUSED:
            self.refused += 1
        if resp.status_code >= 400:
            log.info("HTTP %s for %s", resp.status_code, url)
            return None
        return resp

    def close(self) -> None:
        self.client.close()


# ---------- sitemap ----------

_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"


def _locs(xml_text: str) -> list[str]:
    try:
        root = ET.fromstring(xml_text.encode() if isinstance(xml_text, str) else xml_text)
    except ET.ParseError:
        return []
    return [el.text.strip() for el in root.iter(f"{_NS}loc") if el.text]


def find_product_urls(fetcher: Fetcher, limit: int) -> list[str]:
    """Product page URLs from sitemap.xml. Shopify lists them in sitemap_products_*.xml."""
    resp = fetcher.get(urljoin(fetcher.base_url, "/sitemap.xml"))
    if resp is None:
        return []
    locs = _locs(resp.text)
    child_sitemaps = [u for u in locs if u.endswith(".xml") or "sitemap" in urlparse(u).path]
    product_urls: list[str] = []
    if child_sitemaps:
        for sm in child_sitemaps:
            if "product" not in sm:
                continue
            r = fetcher.get(sm)
            if r is not None:
                product_urls += _locs(r.text)
            if len(product_urls) >= limit:
                break
    else:
        product_urls = locs
    product_urls = [u for u in product_urls if "/products/" in urlparse(u).path]
    # keep order, drop duplicates
    seen, out = set(), []
    for u in product_urls:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out[:limit]


# ---------- page parsing ----------

def _text(el) -> str | None:
    if el is None:
        return None
    t = " ".join(el.get_text(" ", strip=True).split())
    return t or None


def _meta(soup: BeautifulSoup, **attrs) -> str | None:
    el = soup.find("meta", attrs=attrs)
    if el and el.get("content"):
        return " ".join(el["content"].split()) or None
    return None


def _json_ld_products(soup: BeautifulSoup) -> list[dict]:
    found = []
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                types = item.get("@type")
                types = types if isinstance(types, list) else [types]
                if "Product" in types or "ProductGroup" in types:
                    found.append(item)
                if "@graph" in item:
                    stack.extend(item["@graph"] if isinstance(item["@graph"], list) else [item["@graph"]])
            elif isinstance(item, list):
                stack.extend(item)
    return found


def _price_from_offers(offers) -> tuple[float | None, str | None, str | None]:
    """Lowest price, currency, availability from a JSON-LD offers value."""
    if offers is None:
        return None, None, None
    items = offers if isinstance(offers, list) else [offers]
    best = None
    currency = None
    available = None
    for o in items:
        if not isinstance(o, dict):
            continue
        if o.get("@type") == "AggregateOffer" and o.get("lowPrice") is not None:
            price = o.get("lowPrice")
        else:
            price = o.get("price")
        try:
            price = float(str(price).replace(",", ""))
        except (TypeError, ValueError):
            price = None
        if price is not None and (best is None or price < best):
            best = price
            currency = o.get("priceCurrency") or currency
        avail = str(o.get("availability") or "")
        if "InStock" in avail:
            available = "in stock"
        elif avail and available is None:
            available = "out of stock" if "OutOfStock" in avail or "SoldOut" in avail else avail.rsplit("/", 1)[-1]
    return best, currency, available


def parse_page(html: str, url: str, kind: str) -> dict:
    """Extract the fields we compare between checks."""
    soup = BeautifulSoup(html, "html.parser")
    robots = (_meta(soup, name="robots") or "").lower()
    canonical = soup.find("link", rel="canonical")
    snap = {
        "title": _text(soup.title),
        "meta_description": _meta(soup, name="description"),
        "h1": _text(soup.find("h1")),
        "canonical": canonical.get("href") if canonical else None,
        "noindex": "noindex" in robots,
    }
    if kind == "product":
        name = price = currency = availability = None
        products = _json_ld_products(soup)
        if products:
            p = products[0]
            name = p.get("name")
            offers = p.get("offers")
            if offers is None and isinstance(p.get("hasVariant"), list):
                offers = [v.get("offers") for v in p["hasVariant"] if isinstance(v, dict)]
                offers = [o for sub in offers for o in (sub if isinstance(sub, list) else [sub])]
            price, currency, availability = _price_from_offers(offers)
        price_source = "product_data" if price is not None else None
        if price is None:
            raw = _meta(soup, property="og:price:amount") or _meta(soup, property="product:price:amount")
            if raw:
                try:
                    price = float(raw.replace(",", ""))
                except ValueError:
                    price = None
            price_source = "social_tags" if price is not None else None
            currency = currency or _meta(soup, property="og:price:currency") or _meta(
                soup, property="product:price:currency"
            )
        name = name or _meta(soup, property="og:title") or snap["h1"]
        snap.update(
            {
                "name": " ".join(str(name).split()) if name else None,
                "price": price,
                "currency": currency,
                "availability": availability,
                "price_source": price_source,
            }
        )
    snap.update(page_extras(soup, kind, snap.get("price")))
    return snap


def crawl_competitor(
    base_url: str,
    previous: dict[str, dict] | None = None,
    limit: int | None = None,
    delay: float | None = None,
) -> dict[str, dict]:
    """Return {url: {"kind": ..., "snapshot": {...}}} for the home page and tracked product pages.

    The home page snapshot also holds "product_urls": every product URL in the sitemap,
    so we can spot new and removed products even when we only read some of them.
    Products we tracked last time are kept first, then new products, so the tracked set is stable.
    """
    limit = config.MAX_PRODUCTS_PER_COMPETITOR if limit is None else limit
    previous = previous or {}
    fetcher = Fetcher(base_url, delay=delay)
    pages: dict[str, dict] = {}
    try:
        home = fetcher.get(base_url + "/")
        home_html = home.text if home is not None else None
        home_source = None
        if home is None and fetcher.last_status in fetch.REFUSED:
            got = onpage.fetch_html(base_url + "/", robots=fetcher.robots)
            if got:
                home_html, home_source = got["html"], got["source"]
        if home_html is None:
            raise RuntimeError(f"Couldn't open {base_url} (blocked or not reachable).")
        home_snap = parse_page(home_html, base_url + "/", "home")
        if home_source:
            home_snap["source"] = home_source
        all_products = find_product_urls(fetcher, limit=5000)
        home_snap["product_urls"] = all_products
        pages[base_url + "/"] = {"kind": "home", "snapshot": home_snap}

        old_home = previous.get(base_url + "/", {}).get("snapshot", {})
        known_before = set(old_home.get("product_urls") or [])
        tracked_before = [u for u, p in previous.items() if p["kind"] == "product" and u in set(all_products)]
        brand_new = [u for u in all_products if known_before and u not in known_before]
        rest = [u for u in all_products if u not in set(tracked_before) and u not in set(brand_new)]
        # New products are read too (up to 20 extra) so the digest can show their prices.
        to_read = (tracked_before[:limit] + brand_new[:20] + rest)[: limit + min(len(brand_new), 20)]

        skipped = 0
        borrowed = 0
        for url in to_read:
            resp = None
            refused = False
            if fetch.cooling_down(url):
                # The store keeps refusing us: stop asking it rather than hammer it.
                refused = True
            else:
                try:
                    resp = fetcher.get(url)
                except httpx.HTTPError as exc:
                    log.info("Failed %s: %s", url, exc)
                    continue
                refused = resp is None and fetcher.last_status in fetch.REFUSED
            if resp is not None:
                pages[url] = {"kind": "product", "snapshot": parse_page(resp.text, url, "product")}
            elif refused:
                # Still refused after backing off (robots.txt-disallowed pages never get here).
                got = onpage.fetch_html(url, robots=fetcher.robots)
                if got:
                    snap = parse_page(got["html"], url, "product")
                    snap["source"] = got["source"]
                    pages[url] = {"kind": "product", "snapshot": snap}
                    borrowed += 1
                else:
                    skipped += 1
        home_snap["pages_refused"] = skipped          # refused by the store and not recovered
        home_snap["pages_borrowed"] = borrowed        # read through DataForSEO instead (app/intel/onpage.py)
    finally:
        fetcher.close()
    return pages


MIN_PRICES_FOR_TYPICAL = 3


_HANDLE_JUNK = re.compile(r"(^|-)(\d+|[a-f0-9]{8,}|copy|\d+[a-z]?)(?=-|$)")


def product_names_from_urls(urls: list[str], limit: int = 400) -> list[str]:
    """Rough product names from product URLs ("/products/babolat-air-viper-padel-racket" -> "babolat air viper
    padel racket"). Every product in the sitemap, not just the few pages read, so it shows the whole range."""
    out = []
    for u in urls[:limit]:
        handle = urlparse(u).path.rstrip("/").rsplit("/", 1)[-1].lower()
        handle = _HANDLE_JUNK.sub("", handle)
        name = " ".join(w for w in handle.split("-") if w)
        if name:
            out.append(name)
    return out


def site_profile(base_url: str, limit: int = 8, delay: float | None = None) -> dict:
    """Quick look at a store for the analysis screen: home page SEO plus a sample of products."""
    pages = crawl_competitor(base_url, limit=limit, delay=delay)
    home = pages[base_url + "/"]["snapshot"]
    products = [p["snapshot"] for p in pages.values() if p["kind"] == "product"]
    prices = sorted(p["price"] for p in products if p.get("price") is not None)
    currency = next((p["currency"] for p in products if p.get("currency")), None)
    return {
        "url": base_url,
        "title": home.get("title"),
        "meta_description": home.get("meta_description"),
        "h1": home.get("h1"),
        "noindex": home.get("noindex"),
        "product_count": len(home.get("product_urls") or []),
        "sample_products": [
            {"name": p.get("name"), "price": p.get("price"), "currency": p.get("currency"), "url": u,
             "compare_at": p.get("compare_at"), "source": p.get("source")}
            for u, p in ((u, pg["snapshot"]) for u, pg in pages.items() if pg["kind"] == "product")
        ],
        "product_names": product_names_from_urls(home.get("product_urls") or []),
        "promo": home.get("promo"),
        "price_low": prices[0] if prices else None,
        "price_high": prices[-1] if prices else None,
        # One or two products say little about a shop's prices: only give a typical price from 3 or more.
        "price_median": prices[len(prices) // 2] if len(prices) >= MIN_PRICES_FOR_TYPICAL else None,
        "currency": currency,
        # Google Search and Shopping read prices from Product structured data, not from og:price social tags.
        "products_with_price_data": sum(1 for p in products if p.get("price") is not None and p.get("price_source") != "social_tags"),
        "products_checked": len(products),
        # Product pages the store refused (rate limit / bot protection) or that we skipped once it kept refusing.
        "products_refused": home.get("pages_refused") or 0,
        "products_via_dataforseo": home.get("pages_borrowed") or 0,
    }
