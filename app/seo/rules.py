"""SEO rules, following the rule list in the engineering plan (IDX, CNT, IMG, LNK, ECO, SOC, TEC, AIR).

Each rule reads PageFacts and returns zero or more findings. A finding says what's wrong,
why it matters, and how to fix it, with Shopify-specific steps where they differ.
Thresholds are common Google display behaviour, not hard Google rules, so wording says "usually".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlparse

from app.seo.facts import PageFacts, has_filter_params

RULE_VERSION = "2026.12.4"
# AIR-08 (AI crawlers see only part of the text) is extension-only: it needs the rendered page.

CRITICAL, WARNING, TIP, INFO = "critical", "warning", "tip", "info"
CATEGORIES = {
    "IDX": "Indexability",
    "CNT": "Content",
    "IMG": "Images",
    "LNK": "Links",
    "ECO": "Ecommerce",
    "SOC": "Social",
    "TEC": "Technical",
    "AIR": "AI readiness",
    "SPD": "Speed",
    "SEC": "Security",
    "ACC": "Accessibility",
    "SCH": "Structured data",
    "CRL": "Site structure",
    "OFF": "Authority",
}

AI_SEARCH_BOTS = ["OAI-SearchBot", "ChatGPT-User", "PerplexityBot", "Claude-SearchBot", "Bingbot"]
AI_TRAINING_BOTS = ["GPTBot", "ClaudeBot", "Google-Extended", "CCBot"]
RANKABLE = {"home", "product", "collection"}
# BCP 47 language tag as hreflang uses it: language, optional script (zh-Hans), optional region (en-GB, es-419).
LANG_RE = re.compile(r"^(x-default|[a-z]{2,3}(-[A-Za-z]{4})?(-[A-Za-z]{2}|-\d{3})?)$", re.I)


@dataclass
class Finding:
    rule: str
    severity: str
    title: str
    detail: str
    fix: str
    fix_shopify: str = ""

    @property
    def category(self) -> str:
        return CATEGORIES.get(self.rule.split("-")[0], "Answer engines")

    def as_dict(self) -> dict:
        return {
            "rule": self.rule, "severity": self.severity, "category": self.category, "title": self.title,
            "detail": self.detail, "fix": self.fix, "fix_shopify": self.fix_shopify,
        }


RULES: list[tuple[str, Callable[[PageFacts], list[Finding]]]] = []


def rule(rule_id: str):
    def wrap(fn):
        RULES.append((rule_id, fn))
        return fn
    return wrap


def F(rule_id, severity, title, detail, fix, fix_shopify=""):
    return [Finding(rule_id, severity, title, detail, fix, fix_shopify)]


def _path(url: str) -> str:
    p = urlparse(url)
    return p.path.rstrip("/") or "/"


# ---------------- Indexability ----------------

@rule("IDX-01")
def noindex(f: PageFacts):
    if (f.page_type in RANKABLE or f.key_page) and ("noindex" in f.meta_robots or "noindex" in f.x_robots_tag):
        return F("IDX-01", CRITICAL, "Page is hidden from Google (noindex)",
                 f"This {f.page_type} page tells Google not to index it, so it can't appear in search results.",
                 "Remove the noindex robots tag or X-Robots-Tag header.",
                 "Check your theme's theme.liquid for a robots meta tag, and any SEO app that sets noindex. For a product, make sure it is Active and published to the Online Store.")
    return []


@rule("IDX-02")
def robots_blocks(f: PageFacts):
    if f.robots_disallows_googlebot:
        return F("IDX-02", CRITICAL, "robots.txt blocks Google from this page",
                 "Googlebot is not allowed to crawl this address.",
                 "Remove the Disallow rule that matches this page.",
                 "Online Store > Themes > Edit code > robots.txt.liquid (if you added one). Shopify's default robots.txt doesn't block product pages.")
    return []


@rule("IDX-03")
def bad_status(f: PageFacts):
    if f.status >= 400:
        return F("IDX-03", CRITICAL, f"Page returns an error (HTTP {f.status})",
                 "Google drops pages that return errors.", "Fix the page or redirect it to the closest live page.",
                 "Online Store > Navigation > URL Redirects: redirect the old address to a live product or collection.")
    soft = f.status == 200 and f.word_count < 150 and re.search(r"\b(page not found|404|no longer available|doesn't exist)\b", f.main_text.lower() or "")
    if soft:
        return F("IDX-03", CRITICAL, "Looks like a 'not found' page that returns OK (soft 404)",
                 "The page says it can't be found but tells Google everything is fine.",
                 "Return a real 404 status, or redirect to a relevant page.")
    return []


@rule("IDX-04")
def canonical_missing(f: PageFacts):
    if f.status == 200 and not f.canonicals:
        return F("IDX-04", WARNING, "No canonical link",
                 "A canonical link tells Google which address is the main one when the same page has several.",
                 "Add <link rel=\"canonical\" href=\"...\"> in the page head.",
                 "Shopify themes add this with {{ canonical_url }} in theme.liquid. If it's missing, your theme was edited: add it back.")
    return []


@rule("IDX-05")
def canonical_elsewhere(f: PageFacts):
    if not f.canonicals:
        return []
    c = f.canonicals[0]
    if f.canonical_status is not None and f.canonical_status != 200:
        return F("IDX-05", CRITICAL, "Canonical points to a broken or redirected page",
                 f"The canonical link points to {c}, which returns HTTP {f.canonical_status}.",
                 "Point the canonical at the live address of this page.")
    if _path(c) != _path(f.final_url) or urlparse(c).netloc.lower() != urlparse(f.final_url).netloc.lower():
        if f.page_type == "product" and "/collections/" in f.final_url and _path(c).startswith("/products/"):
            return []  # correct Shopify behaviour, see IDX-11
        if has_filter_params(f.url):
            return []
        return F("IDX-05", WARNING, "Canonical points to a different page",
                 f"This page asks Google to rank {c} instead of itself.",
                 "If this page should rank on its own, set its canonical to its own address.")
    return []


@rule("IDX-06")
def canonical_multiple(f: PageFacts):
    if len(set(f.canonicals)) > 1 or f.canonical_in_body:
        why = "several different canonical links" if len(set(f.canonicals)) > 1 else "a canonical link outside the page head"
        return F("IDX-06", WARNING, "Conflicting canonical links",
                 f"The page has {why}; Google may ignore all of them.",
                 "Keep exactly one canonical link, in the <head>.",
                 "This usually happens when an SEO app adds its own canonical as well as the theme. Turn one of them off.")
    return []


@rule("IDX-07")
def redirects(f: PageFacts):
    out = []
    if f.redirect_hops > 1:
        out += F("IDX-07", WARNING, f"Redirect chain ({f.redirect_hops} hops)",
                 "Each extra redirect slows the page and can lose ranking signals.",
                 "Link and redirect straight to the final address.")
    if f.http_redirects_to_https is False:
        out += F("IDX-07", WARNING, "The http:// version doesn't redirect to https://",
                 "Visitors and Google can reach an insecure copy of the site.",
                 "Redirect all http:// requests to https://.",
                 "Online Store > Domains: make sure SSL is active and your primary domain is set.")
    return out


@rule("IDX-08")
def not_in_sitemap(f: PageFacts):
    if f.in_sitemap is False and f.page_type in ("product", "collection"):
        return F("IDX-08", TIP, "Page isn't in the sitemap",
                 "Sitemaps help Google find pages quickly.",
                 "Add the page to sitemap.xml.",
                 "Shopify builds the sitemap itself: unlisted pages are usually unpublished or hidden from the Online Store channel.")
    return []


@rule("IDX-09")
def hreflang(f: PageFacts):
    if not f.hreflangs:
        return []
    bad = [code for code, _ in f.hreflangs if not LANG_RE.match(code)]
    me = {(_path(u), urlparse(u).netloc) for u in [f.final_url] + f.canonicals[:1]}
    self_ref = any((_path(href), urlparse(href).netloc) in me for _, href in f.hreflangs)
    problems = []
    if bad:
        problems.append(f"invalid language codes: {', '.join(bad[:5])}")
    if not self_ref:
        problems.append("no hreflang entry pointing back at this page")
    if problems:
        return F("IDX-09", WARNING, "Language/region tags (hreflang) have errors", "; ".join(problems).capitalize() + ".",
                 "Use codes like en-GB, include this page in its own list.",
                 "Settings > Markets handles hreflang automatically; errors usually come from apps or manual theme code.")
    return []


@rule("IDX-10")
def mixed(f: PageFacts):
    if f.mixed_content:
        return F("IDX-10", WARNING, f"{len(f.mixed_content)} insecure (http://) files on a secure page",
                 f"Browsers may block them and show a warning. First: {f.mixed_content[0][:100]}",
                 "Change those file links to https://.")
    return []


@rule("IDX-11")
def shopify_collection_product(f: PageFacts):
    if f.page_type == "product" and "/collections/" in f.final_url and f.canonicals and not _path(f.canonicals[0]).startswith("/products/"):
        return F("IDX-11", WARNING, "Product has two addresses without the right canonical",
                 "This product opens at /collections/.../products/... and its canonical doesn't point at /products/....",
                 "Set the canonical to the /products/ address.",
                 "In your theme, link to products with {{ product.url }} rather than {{ product.url | within: collection }}.")
    return []


@rule("IDX-12")
def filtered_indexable(f: PageFacts):
    if has_filter_params(f.url) and not f.canonicals and "noindex" not in f.meta_robots:
        return F("IDX-12", TIP, "Filtered or sorted page can be indexed",
                 "Filter, sort and page-number addresses create many near-duplicate pages.",
                 "Give them a canonical to the main collection page.")
    return []


@rule("IDX-13")
def uncrawlable_links(f: PageFacts):
    if f.uncrawlable_links >= 3:
        return F("IDX-13", TIP, f"{f.uncrawlable_links} links search engines can't follow",
                 "Links with no href, or a javascript: href, work for visitors but crawlers can't follow them to find your pages.",
                 "Use normal <a href=\"/page\"> links for navigation.")
    return []


@rule("IDX-14")
def no_sitemap(f: PageFacts):
    if f.page_type == "home" and f.has_sitemap is False:
        return F("IDX-14", WARNING if f.site_kind == "site" else TIP, "No XML sitemap found",
                 "Neither /sitemap.xml nor a Sitemap: line in robots.txt points to one, so search engines must find every page through links.",
                 "Publish a sitemap.xml, add a 'Sitemap:' line to robots.txt and submit it in Google Search Console.",
                 "Shopify makes /sitemap.xml automatically; if it's missing, check the store isn't password-protected.")
    return []


@rule("TEC-08")
def robots_missing(f: PageFacts):
    if f.page_type == "home" and f.has_robots_txt is False:
        return F("TEC-08", TIP, "No robots.txt file",
                 "Crawlers treat a missing robots.txt as 'allow everything', which is fine, but you lose the place to list your sitemap and control crawlers.",
                 "Add /robots.txt with 'User-agent: *', 'Allow: /' and a 'Sitemap:' line.")
    return []


# ---------------- Content ----------------

@rule("CNT-01")
def title_missing(f: PageFacts):
    if not f.title:
        return F("CNT-01", CRITICAL, "Page title is missing",
                 "Google uses the title as the blue link in results.",
                 "Add a title that says what the page is about.",
                 "Products: edit the product > Search engine listing > Page title. Home: Online Store > Preferences.")
    return []


@rule("CNT-02")
def title_length(f: PageFacts):
    if not f.title:
        return []
    n = len(f.title)
    if n > 60:
        return F("CNT-02", WARNING, f"Title is long ({n} characters)",
                 f"Google usually cuts titles off at about 60 characters: \"{f.title[:80]}\"",
                 "Put the most important words first and trim to 60 characters.",
                 "Edit the page's Search engine listing > Page title.")
    if n < 20:
        return F("CNT-02", WARNING, f"Title is short ({n} characters)",
                 f"\"{f.title}\" doesn't give Google much to go on.",
                 "Aim for 30–60 characters: what it is, a key detail, then your brand.",
                 "Edit the page's Search engine listing > Page title.")
    return []


@rule("CNT-04")
def title_has_name(f: PageFacts):
    if f.page_type not in ("product", "collection") or not f.title:
        return []
    name = (f.products[0].get("name") if f.products else None) or (f.h1s[0] if f.h1s else None)
    if not name:
        return []
    words = [w for w in re.findall(r"[a-z0-9]+", name.lower()) if len(w) > 2]
    if words and not any(w in f.title.lower() for w in words):
        return F("CNT-04", TIP, "Title doesn't mention the product name",
                 f"The page is about \"{name}\" but the title doesn't say so.",
                 "Include the product or collection name in the title.")
    return []


@rule("CNT-05")
def desc_missing(f: PageFacts):
    if f.status == 200 and not f.meta_description:
        return F("CNT-05", WARNING, "No meta description",
                 "Without one, Google picks text from the page for the snippet under your link, often badly.",
                 "Write a 70–155 character description that sells the click.",
                 "Edit the page > Search engine listing > Meta description. Home: Online Store > Preferences.")
    return []


@rule("CNT-06")
def desc_length(f: PageFacts):
    if not f.meta_description:
        return []
    n = len(f.meta_description)
    if n > 155:
        return F("CNT-06", TIP, f"Meta description is long ({n} characters)", "Google usually cuts it off at about 155 characters.",
                 "Trim it, keeping the key selling point early.")
    if n < 50:
        return F("CNT-06", TIP, f"Meta description is short ({n} characters)", "There's room to say more about why to click.",
                 "Aim for 70–155 characters.")
    return []


@rule("CNT-07")
def h1(f: PageFacts):
    if f.status != 200:
        return []
    if not f.h1s:
        return F("CNT-07", WARNING, "No main heading (H1)", "The H1 tells visitors and Google what the page is about.",
                 "Add one H1 with the page's main topic.",
                 "Some themes show the logo as the H1 on the home page only; check the theme's header and product templates.")
    if len(f.h1s) > 1:
        return F("CNT-07", WARNING, f"{len(f.h1s)} main headings (H1)", f"Several H1s blur the page's topic: {', '.join(repr(h[:40]) for h in f.h1s[:3])}.",
                 "Keep one H1 and make the others H2.",
                 "Often caused by a theme section or app adding its own H1. Change it to H2 in the section's settings or code.")
    return []


@rule("CNT-08")
def heading_skip(f: PageFacts):
    levels = [lvl for lvl, t in f.headings if t]
    for a, b in zip(levels, levels[1:]):
        if b > a + 1:
            return F("CNT-08", TIP, f"Heading levels skip (H{a} to H{b})",
                     "Skipped levels make the page outline harder for screen readers and search engines.",
                     "Use headings in order: H1, then H2, then H3.")
    return []


@rule("CNT-09")
def thin(f: PageFacts):
    if f.page_type == "product":
        desc = " ".join(str(p.get("description") or "") for p in f.products)
        words = len(desc.split()) if desc.strip() else f.word_count
        if words < 100:
            return F("CNT-09", WARNING, f"Thin product description (about {words} words)",
                     "Short descriptions give Google and shoppers little reason to choose this product.",
                     "Write at least 100 words: what it is, who it's for, materials, sizes, care, delivery.",
                     "Edit the product > Description.")
    if f.page_type == "collection" and f.paragraph_words < 30:
        return F("CNT-09", WARNING, "Collection page has little or no intro text",
                 "Collection pages rank better with a short introduction about the range.",
                 "Add 50–150 words above or below the products.",
                 "Products > Collections > edit > Description (your theme must show it).")
    return []


def _shingles(text: str, n: int = 5) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {" ".join(words[i:i + n]) for i in range(max(0, len(words) - n + 1))}


@rule("CNT-10")
def copied_description(f: PageFacts):
    if f.page_type != "product" or not f.competitor_descriptions:
        return []
    mine = " ".join(str(p.get("description") or "") for p in f.products) or f.main_text
    a = _shingles(mine)
    if len(a) < 20:
        return []
    best = max((len(a & _shingles(o)) / len(a) for o in f.competitor_descriptions if o), default=0)
    if best >= 0.5:
        return F("CNT-10", WARNING, f"Description is {round(best * 100)}% the same as a competitor's",
                 "Copied (often manufacturer) descriptions give Google no reason to rank you over other sellers.",
                 "Rewrite it in your own words with your own details and photos.",
                 "Edit the product > Description.")
    return []


@rule("CNT-11")
def lang(f: PageFacts):
    if not f.lang:
        return F("CNT-11", TIP, "Page language not set", "The <html lang> attribute tells browsers and Google the language.",
                 "Add lang=\"en-GB\" to the <html> tag.", "In theme.liquid: <html lang=\"{{ request.locale.iso_code }}\">.")
    return []


# ---------------- Images ----------------

@rule("IMG-01")
def alt_missing(f: PageFacts):
    content = [i for i in f.images if i["role"] != "presentation" and i["alt"] != ""]
    missing = [i for i in content if i["alt"] is None]
    if missing:
        return F("IMG-01", WARNING, f"{len(missing)} of {len(content)} images have no description (alt text)",
                 "Alt text helps blind shoppers and lets your images appear in Google Images.",
                 "Describe each product image in a few words.",
                 "Products > open product > click each image > Add alt text.")
    return []


_FILENAME_ALT = re.compile(r"^(img|dsc|image|photo|untitled)?[_\- ]?\d+(\.(jpe?g|png|webp))?$|\.(jpe?g|png|webp|gif)$", re.I)


@rule("IMG-02")
def main_image_alt(f: PageFacts):
    if f.page_type != "product":
        return []
    big = [i for i in f.images if i.get("in_main", True) and ((i["width"] or 0) >= 300 or "products/" in i["src"] or "/files/" in i["src"])]
    if not big:
        return []
    alt = big[0]["alt"]
    if alt is None or not alt.strip() or _FILENAME_ALT.search(alt.strip()):
        return F("IMG-02", WARNING, "Main product image has no proper description",
                 f"Its alt text is {'missing' if not alt else repr(alt)}.",
                 "Describe the product in the image, e.g. 'Lavender soy candle in amber glass jar'.",
                 "Products > open product > click the first image > Add alt text.")
    return []


@rule("IMG-06")
def filename_alt(f: PageFacts):
    named = [i for i in f.images if i["alt"] and _FILENAME_ALT.search(i["alt"].strip())]
    if len(named) >= 2:
        return F("IMG-06", TIP, f"{len(named)} images use a file name as alt text",
                 f"For example \"{named[0]['alt'][:40]}\". File names don't describe the image to blind visitors or Google Images.",
                 "Replace them with a few words describing what the image shows.",
                 "Products > open product > click the image > Edit alt text.")
    return []


@rule("IMG-04")
def no_dimensions(f: PageFacts):
    missing = [i for i in f.images if not i["width"] or not i["height"]]
    if len(missing) >= 3:
        return F("IMG-04", TIP, f"{len(missing)} images have no width/height",
                 "The page can jump around while images load (layout shift), which Google measures.",
                 "Set width and height on images.",
                 "Use Shopify's image_tag filter, which adds width and height automatically.")
    return []


@rule("IMG-05")
def lazy_hero(f: PageFacts):
    main_imgs = [i for i in f.images if i.get("in_main", True)]
    # If the theme already marks an image as the priority (hero) image, or loads an early image eagerly,
    # the LCP image is handled; only flag when the first large image is the lazy one.
    if any(i.get("fetchpriority") == "high" for i in f.images):
        return []
    first = [i for i in main_imgs[:3] if (i["width"] or 0) >= 300] or main_imgs[:1]
    if any(i["loading"] == "eager" for i in main_imgs[:3]):
        return []
    if first and first[0]["loading"] == "lazy" and f.page_type in ("home", "product"):
        return F("IMG-05", WARNING, "Main image is lazy-loaded",
                 "The first big image loads late, which slows Largest Contentful Paint.",
                 "Don't lazy-load the first image; consider fetchpriority=\"high\".",
                 "In the theme, give the first image loading: 'eager' in image_tag.")
    return []


@rule("IMG-03")
def heavy_images(f: PageFacts):
    imgs = (f.vitals or {}).get("heavy_images") or []
    if imgs:
        first = imgs[0]
        return F("IMG-03", TIP, f"{len(imgs)} image{'s' if len(imgs) > 1 else ''} could be smaller or in a modern format",
                 f"Large or old-format images slow the page. Example: {first['url'][:100]} ({first['kb']} KB).",
                 "Compress images and serve WebP/AVIF.",
                 "Upload images no wider than 2048px; Shopify's CDN serves WebP when you use image_url / image_tag in the theme.")
    return []


# ---------------- Links ----------------

# Statuses that mean "the server refused or failed this time" (rate limits, bot protection, timeouts),
# not "the page is missing". A link with one of these is reported as unchecked, never as broken.
UNCHECKED_STATUSES = {401, 403, 405, 408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 599}


def is_broken_status(code: int) -> bool:
    return code >= 400 and code not in UNCHECKED_STATUSES


@rule("LNK-01")
def broken_links(f: PageFacts):
    broken = [u for u, s in f.link_statuses.items() if is_broken_status(s)]
    if broken:
        return F("LNK-01", WARNING, f"{len(broken)} broken internal link{'s' if len(broken) > 1 else ''}",
                 "Links to missing pages waste visitors' clicks and Google's crawl. First: " + broken[0],
                 "Update or remove the links, or redirect the missing pages.",
                 "Online Store > Navigation > URL Redirects, and check menus under Navigation.")
    return []


@rule("LNK-02")
def few_links(f: PageFacts):
    if f.status == 200 and len(f.internal_links) < 3:
        return F("LNK-02", TIP, "Very few internal links", "Pages with few links in or out are harder for Google to find and value.",
                 "Link to related products and collections.")
    return []


@rule("LNK-03")
def vague_anchors(f: PageFacts):
    if f.vague_anchor_texts:
        return F("LNK-03", TIP, f"{len(f.vague_anchor_texts)} links say only '{f.vague_anchor_texts[0]}'",
                 "Link text should say where it goes.", "Use descriptive link text, like 'See our soy candles'.")
    return []


@rule("LNK-04")
def redirected_links(f: PageFacts):
    redirected = [u for u, s in f.link_statuses.items() if 300 <= s < 400]
    if redirected:
        return F("LNK-04", TIP, f"{len(redirected)} internal links go through a redirect",
                 "Linking straight to the final address is faster. First: " + redirected[0],
                 "Update the links to the final address.")
    return []


@rule("LNK-05")
def noopener(f: PageFacts):
    if f.external_blank_no_noopener:
        return F("LNK-05", TIP, f"{f.external_blank_no_noopener} external links open a new tab without rel=noopener",
                 "A small security and performance issue.", "Add rel=\"noopener\" to links with target=\"_blank\".")
    return []


# ---------------- Structured data and ecommerce ----------------

def _offers(p: dict) -> list[dict]:
    o = p.get("offers")
    out = o if isinstance(o, list) else [o] if o else []
    for v in p.get("hasVariant") or []:
        if isinstance(v, dict) and v.get("offers"):
            vo = v["offers"]
            out += vo if isinstance(vo, list) else [vo]
    return [x for x in out if isinstance(x, dict)]


def _offer_price(o: dict):
    for key in ("price", "lowPrice"):
        try:
            return float(str(o.get(key)).replace(",", ""))
        except (TypeError, ValueError):
            continue
    return None


@rule("ECO-01")
def no_product_schema(f: PageFacts):
    if f.page_type == "product" and f.status == 200 and not f.products:
        return F("ECO-01", CRITICAL, "No Product structured data",
                 "Google can't show price, stock or review stars for this product in results.",
                 "Add Product JSON-LD with name, image, offers (price, currency, availability).",
                 "Most modern Shopify themes include it. If yours doesn't, switch to a current theme or use an SEO app that adds Product schema.")
    return []


@rule("ECO-02")
def offers_incomplete(f: PageFacts):
    if not f.products:
        return []
    offers = _offers(f.products[0])
    if not offers:
        return F("ECO-02", CRITICAL, "Product data has no price (offers)", "Without offers, Google won't show price or stock.",
                 "Add offers with price, priceCurrency and availability.")
    o = offers[0]
    missing = [k for k in ("priceCurrency", "availability") if not o.get(k)] + ([] if _offer_price(o) is not None else ["price"])
    if missing:
        return F("ECO-02", CRITICAL, "Product price data is incomplete", f"Missing: {', '.join(missing)}.",
                 "Add the missing fields to the offer.")
    return []


@rule("ECO-03")
def price_mismatch(f: PageFacts):
    if not f.products or not f.visible_prices or f.site_kind == "site":
        return []
    prices = {p for p in (_offer_price(o) for o in _offers(f.products[0])) if p is not None}
    if prices and not any(abs(v - p) < 0.01 for v in f.visible_prices for p in prices):
        return F("ECO-03", CRITICAL, "Price in Google data doesn't match the price on the page",
                 f"Structured data says {sorted(prices)[0]:g}; the page shows {f.visible_prices[0]:g}. Google can penalise mismatches in Shopping.",
                 "Make the structured data use the same price as the page.",
                 "Usually a theme and an app both outputting Product data, or a discount app changing only the visible price.")
    return []


@rule("ECO-04")
def product_fields(f: PageFacts):
    # Barcodes, brand and shipping are shop concerns: a service or plans page with Product data is left alone.
    if not f.products or f.site_kind == "site":
        return []
    p = f.products[0]
    variants = [v for v in (p.get("hasVariant") if isinstance(p.get("hasVariant"), list) else [p.get("hasVariant")]) if isinstance(v, dict)]
    # a ProductGroup may carry image, brand and identifiers on its variants; Google reads them there
    missing = [k for k in ("image", "brand") if not p.get(k) and not any(v.get(k) for v in variants)]
    if not any(p.get(k) or any(v.get(k) for v in variants) for k in ("sku", "gtin", "gtin13", "gtin12", "gtin8", "gtin14", "mpn", "productGroupID")):
        missing.append("sku/gtin/mpn")
    if missing:
        return F("ECO-04", WARNING, "Product data is missing details", f"Missing: {', '.join(missing)}.",
                 "Add brand, image and an identifier (GTIN barcode if you have one).",
                 "Products > edit > Vendor (brand), SKU and Barcode fields feed this in most themes.")
    return []


@rule("ECO-05")
def no_rating(f: PageFacts):
    if f.page_type == "product" and f.reviews_visible and f.products and not any(p.get("aggregateRating") or p.get("review") for p in f.products) and "AggregateRating" not in f.json_ld_types:
        return F("ECO-05", WARNING, "Reviews on the page but no review stars for Google",
                 "Shoppers can see reviews, but Google can't, so no stars in results.",
                 "Add aggregateRating to the Product data.",
                 "Most review apps (Judge.me, Yotpo, Okendo) have a setting to add review schema. Turn it on.")
    return []


@rule("ECO-06")
def merchant_fields(f: PageFacts):
    if not f.products or f.site_kind == "site":
        return []
    offers = _offers(f.products[0])
    if offers and not any(o.get("shippingDetails") for o in offers) or offers and not any(o.get("hasMerchantReturnPolicy") for o in offers):
        missing = []
        if not any(o.get("shippingDetails") for o in offers):
            missing.append("shipping details")
        if not any(o.get("hasMerchantReturnPolicy") for o in offers):
            missing.append("returns policy")
        return F("ECO-06", WARNING, f"No {' or '.join(missing)} in product data",
                 "Google shows delivery costs and returns in free product listings when they're in the data.",
                 "Add shippingDetails and hasMerchantReturnPolicy to offers.",
                 "Set them in Google Merchant Center (Shipping and returns), or use an SEO app that adds them to schema.")
    return []


@rule("ECO-07")
def oos(f: PageFacts):
    if f.page_type != "product" or not f.products:
        return []
    # Only the product's own buy area: "(sold out)" on one size in a dropdown, or on another product in a
    # "frequently bought together" widget, doesn't mean this product is sold out.
    text = (f.buy_text or f.main_text).lower()
    looks_oos = "sold out" in text[:3000] or "out of stock" in text[:3000]
    avail = " ".join(str(o.get("availability") or "") for o in _offers(f.products[0]))
    if looks_oos and "InStock" in avail and "OutOfStock" not in avail:
        return F("ECO-07", WARNING, "Page says sold out but data says in stock",
                 "Google may show the product as available when it isn't.",
                 "Make availability match: OutOfStock when sold out.")
    return []


@rule("ECO-08")
def variants(f: PageFacts):
    if not f.products:
        return []
    p = f.products[0]
    types = p.get("@type") if isinstance(p.get("@type"), list) else [p.get("@type")]
    offers = p.get("offers")
    multi = isinstance(offers, list) and len(offers) > 1
    if not multi and "ProductGroup" not in types and re.search(r"\b(size|colour|color)\b", f.main_text.lower()[:4000]) and "select" in f.main_text.lower()[:4000]:
        return F("ECO-08", TIP, "Variants aren't described in product data",
                 "Google can show size and colour options when each variant has its own offer.",
                 "Use ProductGroup with hasVariant, or one offer per variant.")
    return []


@rule("ECO-09")
def site_schema(f: PageFacts):
    out = []
    if f.page_type == "collection" and not f.has_breadcrumbs:
        out += F("ECO-09", TIP, "No breadcrumb data on collection page", "Breadcrumbs can replace the URL in Google results.",
                 "Add BreadcrumbList structured data.")
    if f.page_type == "home" and (not f.organization or not f.has_website_schema):
        missing = [x for x, ok in (("Organization", f.organization), ("WebSite", f.has_website_schema)) if not ok]
        out += F("ECO-09", TIP, f"Home page has no {' or '.join(missing)} data",
                 "Helps Google show your brand name, logo and site search.", "Add Organization (logo, social links) and WebSite JSON-LD.",
                 "Many themes add this when your logo and social links are set in Theme settings.")
    return out


@rule("ECO-10")
def json_ld_errors(f: PageFacts):
    out = []
    if f.json_ld_errors:
        out += F("ECO-10", WARNING, f"{f.json_ld_errors} broken structured-data block{'s' if f.json_ld_errors > 1 else ''}",
                 "Google ignores JSON-LD it can't read.", "Fix the JSON syntax (test with Google's Rich Results Test).")
    if len(f.products) > 1 and f.site_kind != "site":  # several plans on a pricing page are fine
        names = {str(p.get("name")) for p in f.products}
        prices = {_offer_price(o) for p in f.products for o in _offers(p)[:1]}
        if len(prices - {None}) > 1 or len(names) > 1:
            out += F("ECO-10", WARNING, f"{len(f.products)} different Product data blocks",
                     "Conflicting product data confuses Google.", "Keep one Product block.",
                     "Usually the theme and an SEO or review app both add Product schema. Turn one off.")
    return out


@rule("ECO-11")
def buying_details(f: PageFacts):
    if f.page_type != "product":
        return []
    text = (" ".join(str(p.get("description") or "") for p in f.products) or f.main_text).lower()
    found = [w for w in ("size", "material", "dimension", "weight", "care", "ingredient", "made from", "fit", "cm", "mm") if w in text]
    if len(found) < 2:
        return F("ECO-11", TIP, "Few buying details", "Shoppers (and AI assistants) look for size, materials, dimensions and care.",
                 "Add a short specs list to the description.")
    return []


@rule("ECO-12")
def sale_price(f: PageFacts):
    if f.page_type != "product" or not f.products or not f.compare_at_prices:
        return []
    prices = {p for p in (_offer_price(o) for o in _offers(f.products[0])) if p is not None}
    was = max(f.compare_at_prices)
    if prices and any(abs(p - was) < 0.01 for p in prices) and min(f.visible_prices or [was]) < was:
        return F("ECO-12", TIP, "Sale price not reflected in product data",
                 f"The page shows a reduced price but the data still says {was:g}.",
                 "Use the sale price as the offer price (optionally add priceSpecification for the original price).")
    return []


# ---------------- Social ----------------

@rule("SOC-01")
def og(f: PageFacts):
    missing = [k for k in ("og:title", "og:description", "og:image") if not f.og.get(k)]
    if missing:
        return F("SOC-01", WARNING, f"Missing social sharing tags: {', '.join(missing)}",
                 "Links shared on Facebook, WhatsApp and others look bare without them.",
                 "Add Open Graph tags.", "Most themes add these; set a social sharing image in Online Store > Preferences.")
    return []


@rule("SOC-02")
def og_size(f: PageFacts):
    try:
        w, h = int(f.og.get("og:image:width", 0)), int(f.og.get("og:image:height", 0))
    except ValueError:
        return []
    if w and h and w / h < 1.5:
        return F("SOC-02", TIP, f"Social image is {'portrait' if h > w else 'square' if h == w else 'not wide enough'} ({w}×{h})",
                 "Facebook, LinkedIn and X show link previews as a wide 1.91:1 box, so this image will be cropped.",
                 "Use a landscape image of 1200×630.", "Online Store > Preferences > Social sharing image.")
    if w and h and (w < 1200 or h < 630):
        return F("SOC-02", TIP, f"Social image is small ({w}×{h})", "Shared links look best with an image of at least 1200×630.",
                 "Use a larger image.", "Online Store > Preferences > Social sharing image.")
    return []


@rule("SOC-03")
def twitter(f: PageFacts):
    if not f.twitter_card:
        return F("SOC-03", TIP, "No twitter:card tag", "Controls how links look on X (Twitter).", "Add <meta name=\"twitter:card\" content=\"summary_large_image\">.")
    return []


# ---------------- Technical ----------------

@rule("TEC-01")
def viewport(f: PageFacts):
    if f.status == 200 and not f.viewport:
        return F("TEC-01", CRITICAL, "Not set up for mobile (no viewport tag)",
                 "Google ranks the mobile version of your site. Without a viewport tag the page shows zoomed out on phones.",
                 "Add <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">.")
    return []


@rule("TEC-02")
def vitals_poor(f: PageFacts):
    v = f.vitals or {}
    poor = [(name, val) for name, key, val in (
        ("Largest Contentful Paint", "lcp_rating", f"{(v.get('lcp_ms') or 0) / 1000:.1f}s"),
        ("Interaction to Next Paint", "inp_rating", f"{v.get('inp_ms') or 0:.0f}ms"),
        ("Layout shift", "cls_rating", f"{v.get('cls') or 0:.2f}"),
    ) if v.get(key) == "poor"]
    if poor:
        src = "real visitors (Chrome data)" if v.get("source") == "field" else "a lab test"
        return F("TEC-02", WARNING, "Page speed is poor (Core Web Vitals)",
                 f"From {src}: " + ", ".join(f"{n} {val}" for n, val in poor) + ". Slow pages rank and convert worse.",
                 "Remove unused apps and scripts, compress images, avoid lazy-loading the main image.",
                 "Each Shopify app adds code; uninstall ones you don't use and remove their leftover theme code.")
    return []


@rule("TEC-03")
def vitals_meh(f: PageFacts):
    v = f.vitals or {}
    if any(v.get(k) == "poor" for k in ("lcp_rating", "inp_rating", "cls_rating")):
        return []
    meh = [n for n, k in (("loading (LCP)", "lcp_rating"), ("responsiveness (INP)", "inp_rating"), ("layout shift (CLS)", "cls_rating")) if v.get(k) == "needs_improvement"]
    if meh:
        return F("TEC-03", TIP, "Page speed needs improvement", "Core Web Vitals need work on " + ", ".join(meh) + ".",
                 "See the PageSpeed Insights report for this page for specific fixes.")
    return []


@rule("TEC-07")
def not_https(f: PageFacts):
    if urlparse(f.final_url).scheme != "https":
        return F("TEC-07", CRITICAL, "Page isn't secure (no HTTPS)",
                 "Browsers mark the page 'Not secure' and Google prefers secure pages.",
                 "Serve the site over HTTPS and redirect http:// to https://.",
                 "Online Store > Domains: make sure SSL is active (Shopify provides it free).")
    return []


@rule("TEC-04")
def heavy(f: PageFacts):
    if f.html_bytes > 1_000_000 or f.blocking_head_resources > 50:
        return F("TEC-04", TIP, "Heavy page code",
                 f"HTML is {f.html_bytes // 1024} KB with {f.blocking_head_resources} render-blocking files.",
                 "Remove unused apps and scripts.", "Uninstalled Shopify apps often leave code in theme.liquid; remove it.")
    return []


@rule("TEC-05")
def js_only(f: PageFacts):
    if f.status == 200 and f.word_count < 40 and f.script_count > 10:
        return F("TEC-05", WARNING, "Content seems to need JavaScript",
                 f"Only about {f.word_count} words are in the page's HTML. Google and AI tools may not see the rest.",
                 "Render important content in the HTML (server-side).")
    return []


@rule("TEC-06")
def favicon(f: PageFacts):
    if f.page_type == "home" and not f.favicon:
        return F("TEC-06", TIP, "No favicon", "Google shows the favicon next to your result on mobile.",
                 "Add a site icon.", "Online Store > Themes > Customize > Theme settings > Favicon.")
    return []


# ---------------- AI-search readiness ----------------

@rule("AIR-01")
def ai_bots(f: PageFacts):
    out = []
    if f.robots_blocked_ai_search:
        out += F("AIR-01", CRITICAL, "AI search tools are blocked",
                 f"robots.txt blocks {', '.join(f.robots_blocked_ai_search)}, so ChatGPT, Perplexity and similar can't cite your site.",
                 "Allow AI search crawlers in robots.txt.", "Online Store > Themes > Edit code > robots.txt.liquid.")
    if f.robots_blocked_ai_training and f.page_type == "home":
        out += F("AIR-01", INFO, "AI training crawlers are blocked",
                 f"robots.txt blocks {', '.join(f.robots_blocked_ai_training)}. That's a business choice, not an error.",
                 "No action needed unless you want your content used for AI training.")
    return out


@rule("AIR-02")
def facts_in_html(f: PageFacts):
    if f.page_type == "product" and not f.products and not f.og.get("og:price:amount") and not f.visible_prices:
        return F("AIR-02", WARNING, "Price isn't in the page's HTML",
                 "Price and stock seem to load only with JavaScript or in images, so AI assistants and Google may miss them.",
                 "Put price, availability and key specs in the HTML.")
    return []


@rule("AIR-03")
def faq(f: PageFacts):
    if f.page_type in ("product", "collection") and not f.has_faq:
        return F("AIR-03", TIP, "No FAQ section", "AI assistants and Google pick up clear answers to common buyer questions.",
                 "Add 3–5 FAQs (delivery, sizing, care, returns).",
                 "Add a collapsible-content section in the theme editor, or use metafields for per-product FAQs.")
    return []


@rule("AIR-04")
def llms(f: PageFacts):
    if f.page_type == "home" and f.has_llms_txt is False:
        return F("AIR-04", INFO, "No /llms.txt (optional)",
                 "A community proposal that summarises your site for AI tools. Google says it doesn't use it, and no major AI "
                 "search engine has confirmed using it, so it doesn't affect your score.",
                 "Optional: add /llms.txt with a short description and links to your key pages.")
    return []


@rule("AIR-05")
def org_sameas(f: PageFacts):
    if f.page_type == "home" and not (f.organization and f.organization.get("sameAs")):
        return F("AIR-05", TIP, "Brand isn't linked to your social profiles",
                 "Organization data with sameAs links helps Google and AI tools recognise your brand.",
                 "Add Organization JSON-LD with sameAs links to your social profiles.",
                 "Add your social links in Theme settings > Social media; many themes then output them.")
    return []


@rule("AIR-09")
def nosnippet(f: PageFacts):
    directives = f.meta_robots + "," + f.x_robots_tag
    if "nosnippet" in directives or re.search(r"max-snippet\s*:\s*0\b", directives):
        return F("AIR-09", WARNING, "Page forbids quoting (nosnippet)",
                 "Google and AI answers can't quote text from this page, so it rarely gets cited.",
                 "Remove nosnippet / max-snippet:0 from the robots tag unless you need it.",
                 "Check theme.liquid and SEO apps for a robots meta tag with nosnippet.")
    return []


@rule("AIR-06")
def buying_guides(f: PageFacts):
    if f.page_type != "home" or not f.ai_shelf_topics:
        return []
    links = " ".join((l["href"] + " " + l["text"]).lower() for l in f.internal_links)
    guide_words = ("guide", "best", " vs ", "-vs-", "compare", "how-to", "how to")
    covered = [t for t in f.ai_shelf_topics if t.lower() in links and any(g in links for g in guide_words)]
    missing = [t for t in f.ai_shelf_topics if t not in covered]
    if missing:
        return F("AIR-06", TIP, "No buying guides for your key categories",
                 f"AI assistants answering 'best {missing[0]}' questions look for comparison and buying-guide pages. None found for: {', '.join(missing[:5])}.",
                 "Write a buying guide or comparison page for each category.",
                 "Online Store > Blog posts, linked from the matching collection.")
    return []


@rule("AIR-07")
def merchant_center(f: PageFacts):
    if f.page_type == "home" and f.merchant_center is False:
        return F("AIR-07", TIP, "Products aren't in Google Merchant Center",
                 "Free product listings in Google Shopping and AI shopping answers use the Merchant Center feed.",
                 "Connect a Merchant Center product feed.",
                 "Install Shopify's Google & YouTube app and connect Merchant Center.")
    return []


# Extra how-to steps for WordPress / WooCommerce (Yoast / Rank Math). Same text as extension/engine/rules.js.
FIX_WORDPRESS = {
    "IDX-01": "Edit the page > Yoast SEO > Advanced > 'Allow search engines to show this page' = Yes. Also check Settings > Reading > 'Discourage search engines' is off.",
    "IDX-04": "Yoast and Rank Math add canonicals automatically; if missing, check the SEO plugin is active.",
    "CNT-01": "Edit the page > Yoast/Rank Math box > SEO title.",
    "CNT-02": "Edit the page > Yoast/Rank Math box > SEO title.",
    "CNT-05": "Edit the page > Yoast/Rank Math box > Meta description.",
    "CNT-06": "Edit the page > Yoast/Rank Math box > Meta description.",
    "IMG-01": "Media > Library > click each image > Alternative Text.",
    "ECO-01": "WooCommerce adds Product schema; Yoast WooCommerce SEO or Rank Math improve it.",
    "ECO-04": "Products > edit > Inventory > SKU, and add a brand (Products > Brands in WooCommerce 9.6+).",
    "ECO-06": "Rank Math Pro and Yoast WooCommerce SEO can add shipping and returns to Product schema.",
    "SOC-01": "Yoast > Social, or Rank Math > Titles & Meta > Social, sets Open Graph tags.",
    "AIR-01": "Yoast and Rank Math let you edit robots.txt under Tools > File editor.",
    "AIR-05": "Yoast > Settings > Site representation > Other profiles (adds sameAs)."
}


def platform_fix(finding: dict, platform: str) -> str:
    """The platform-specific fix for a finding, or "" when we have none for this platform."""
    if platform == "shopify":
        return finding.get("fix_shopify") or ""
    if platform in ("wordpress", "woocommerce"):
        return FIX_WORDPRESS.get(finding["rule"], "")
    return ""


def run_rules(f: PageFacts) -> list[Finding]:
    out: list[Finding] = []
    for _id, fn in RULES:
        out += fn(f)
    return out


def _canon_key(url: str) -> str:
    u = urlparse(url)
    return f"{u.netloc.lower().removeprefix('www.')}{u.path.rstrip('/') or '/'}?{u.query}"


def site_rules(pages: list[PageFacts]) -> list[tuple[str, Finding]]:
    """Rules that compare pages of the same site (CNT-03 duplicate titles, CNT-06 duplicate descriptions)."""
    out = []
    by_title: dict[str, list[str]] = {}
    by_desc: dict[str, list[str]] = {}
    for p in pages:
        if p.canonicals and _canon_key(p.canonicals[0]) != _canon_key(p.final_url):
            continue  # a copy that points Google at its main page isn't competing with it
        if p.title:
            by_title.setdefault(p.title.lower(), []).append(p.final_url)
        if p.meta_description:
            by_desc.setdefault(p.meta_description.lower(), []).append(p.final_url)
    for title, urls in by_title.items():
        if len(urls) > 1:
            for u in urls:
                out.append((u, Finding("CNT-03", WARNING, "Same title as another page",
                                       f"{len(urls)} pages share the title \"{title[:70]}\".", "Give each page its own title.")))
    for desc, urls in by_desc.items():
        if len(urls) > 1:
            for u in urls:
                out.append((u, Finding("CNT-06", TIP, "Same meta description as another page",
                                       f"{len(urls)} pages share one description.", "Write a unique description per page.")))
    return out


def score(findings: list[dict]) -> int:
    """Start at 100. Critical -15 (max 45), warning -5 (max 30), tip -1 (max 10)."""
    c = sum(1 for x in findings if x["severity"] == CRITICAL)
    w = sum(1 for x in findings if x["severity"] == WARNING)
    t = sum(1 for x in findings if x["severity"] == TIP)
    return max(0, 100 - min(45, 15 * c) - min(30, 5 * w) - min(10, t))


# Default severity of each rule (some rules can raise or lower it, noted with "/").
DEFAULT_SEVERITY = {
    "IDX-01": "critical", "IDX-02": "critical", "IDX-03": "critical", "IDX-04": "warning", "IDX-05": "warning/critical",
    "IDX-06": "warning", "IDX-07": "warning", "IDX-08": "tip", "IDX-09": "warning", "IDX-10": "warning", "IDX-11": "warning",
    "IDX-12": "tip", "CNT-01": "critical", "CNT-02": "warning", "CNT-03": "warning", "CNT-04": "tip", "CNT-05": "warning",
    "CNT-06": "tip", "CNT-07": "warning", "CNT-08": "tip", "CNT-09": "warning", "CNT-10": "warning", "CNT-11": "tip",
    "IMG-01": "warning", "IMG-02": "warning", "IMG-03": "tip", "IMG-04": "tip", "IMG-05": "warning",
    "LNK-01": "warning", "LNK-02": "tip", "LNK-03": "tip", "LNK-04": "tip", "LNK-05": "tip",
    "ECO-01": "critical", "ECO-02": "critical", "ECO-03": "critical", "ECO-04": "warning", "ECO-05": "warning",
    "ECO-06": "warning", "ECO-07": "warning", "ECO-08": "tip", "ECO-09": "tip", "ECO-10": "warning", "ECO-11": "tip",
    "ECO-12": "tip", "SOC-01": "warning", "SOC-02": "tip", "SOC-03": "tip", "TEC-01": "critical", "TEC-02": "warning",
    "TEC-03": "tip", "TEC-04": "tip", "TEC-05": "warning", "TEC-06": "tip", "AIR-01": "critical/info", "AIR-02": "warning",
    "AIR-03": "tip", "AIR-04": "info", "AIR-05": "tip", "AIR-06": "tip", "AIR-07": "tip",
    "AIR-09": "warning", "TEC-07": "critical", "IDX-13": "tip", "IDX-14": "warning/tip", "TEC-08": "tip", "IMG-06": "tip",
}
# What each rule needs beyond the page HTML.
NEEDS = {
    "IDX-02": "robots.txt", "AIR-01": "robots.txt", "IDX-07": "fetch", "IDX-08": "sitemap", "AIR-04": "fetch",
    "LNK-01": "fetch", "LNK-04": "fetch", "IMG-03": "pagespeed", "TEC-02": "pagespeed", "TEC-03": "pagespeed",
    "CNT-03": "several pages", "IDX-14": "sitemap", "TEC-08": "robots.txt", "CNT-10": "competitor pages", "AIR-06": "owner input", "AIR-07": "owner input",
}


def catalogue() -> list[dict]:
    out = []
    for rid in IMPLEMENTED:
        fn = dict(RULES).get(rid)
        doc = (fn.__name__.replace("_", " ") if fn else "duplicate titles/descriptions across pages")
        out.append({"id": rid, "category": CATEGORIES[rid.split("-")[0]], "severity": DEFAULT_SEVERITY[rid],
                    "check": doc, "needs": NEEDS.get(rid, "page html")})
    return out


from app.seo import checks as _checks  # noqa: E402,F401  (registers the Dec 2026 page checks)

DEFAULT_SEVERITY.update({
    "TEC-09": "tip", "TEC-10": "warning", "TEC-11": "warning", "TEC-12": "warning", "TEC-13": "tip", "TEC-14": "tip",
    "TEC-15": "warning", "TEC-16": "warning/tip", "TEC-17": "tip", "TEC-18": "warning", "TEC-19": "tip", "TEC-20": "warning",
    "SPD-01": "warning/tip", "SPD-02": "tip", "SPD-03": "warning/tip", "SEC-01": "warning/tip", "SEC-02": "tip", "SEC-03": "tip",
    "LNK-06": "warning", "LNK-07": "warning", "LNK-08": "tip", "CRL-01": "tip", "CNT-12": "tip", "SOC-04": "tip",
    "SCH-01": "warning", "SCH-02": "tip", "SCH-03": "tip", "ACC-01": "warning", "ACC-02": "warning", "ACC-03": "tip",
    "ACC-04": "warning", "ACC-05": "tip",
})
NEEDS.update({"TEC-15": "response headers", "TEC-16": "fetch", "SEC-01": "response headers", "SEC-02": "response headers",
              "SPD-01": "lighthouse", "SPD-02": "lighthouse", "SPD-03": "lighthouse"})

IMPLEMENTED = sorted({r for r, _ in RULES} | {"CNT-03"})
