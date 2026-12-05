"""Turn a fetched page into PageFacts: everything the rules need, with no judgement.

Rules never look at raw HTML; they only read these facts. That keeps extraction
and judgement separate and easy to test.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urljoin, urlparse

from bs4 import BeautifulSoup

MONEY_RE = re.compile(r"(?:£|\$|€)\s?(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)")


@dataclass
class PageFacts:
    url: str
    final_url: str
    status: int
    page_type: str                       # home | product | collection | other
    is_shopify: bool = False
    platform: str = "other"              # shopify | woocommerce | wordpress | wix | squarespace | webflow | other
    site_kind: str = "shop"              # shop (sells products online) | site (services, education, SaaS, local...)
    key_page: bool = False               # a main page of a non-shop site (services, pricing, about...)
    redirect_hops: int = 0
    http_redirects_to_https: bool | None = None
    x_robots_tag: str = ""
    html_bytes: int = 0
    robots_disallows_googlebot: bool = False
    robots_blocked_ai_search: list[str] = field(default_factory=list)
    robots_blocked_ai_training: list[str] = field(default_factory=list)
    in_sitemap: bool | None = None
    has_llms_txt: bool | None = None

    lang: str | None = None
    title: str | None = None
    title_count: int = 0
    meta_description: str | None = None
    meta_robots: str = ""
    viewport: bool = False
    favicon: bool = False
    canonicals: list[str] = field(default_factory=list)
    canonical_in_body: bool = False
    canonical_status: int | None = None
    hreflangs: list[tuple[str, str]] = field(default_factory=list)
    headings: list[tuple[int, str]] = field(default_factory=list)
    h1s: list[str] = field(default_factory=list)
    word_count: int = 0
    main_text: str = ""
    buy_text: str = ""                   # main text without dropdown options and recommendation/bundle widgets (ECO-07)
    paragraph_words: int = 0             # words inside <p> tags in the main content (intro/description copy)
    script_count: int = 0
    blocking_head_resources: int = 0
    mixed_content: list[str] = field(default_factory=list)

    images: list[dict] = field(default_factory=list)       # src, alt (None = no attribute), width, height, loading, role, index
    internal_links: list[dict] = field(default_factory=list)  # href, text
    external_blank_no_noopener: int = 0
    vague_anchor_texts: list[str] = field(default_factory=list)
    link_statuses: dict[str, int] = field(default_factory=dict)

    og: dict[str, str] = field(default_factory=dict)
    twitter_card: str | None = None

    json_ld_errors: int = 0
    json_ld_types: list[str] = field(default_factory=list)
    products: list[dict] = field(default_factory=list)       # Product / ProductGroup objects
    organization: dict | None = None
    has_website_schema: bool = False
    has_breadcrumbs: bool = False
    has_faq: bool = False
    visible_prices: list[float] = field(default_factory=list)
    compare_at_prices: list[float] = field(default_factory=list)
    reviews_visible: bool = False
    uncrawlable_links: int = 0           # <a> with no href or a javascript: href (Lighthouse "crawlable-anchors")

    # Answer-engine (AEO) facts, see app/seo/aeo.py
    json_ld_items: list[dict] = field(default_factory=list)   # every JSON-LD object (capped), for entity checks
    external_links: list[dict] = field(default_factory=list)  # links to other sites in the main content: href, text
    sections: list[dict] = field(default_factory=list)        # {level, heading, words} for each H2/H3 section of the main content
    question_headings: int = 0
    first_paragraph: str = ""
    lists: int = 0                       # <ul>/<ol> with 3+ items in the main content
    tables: int = 0
    stats_count: int = 0                 # concrete numbers: %, money, years, counts with units
    author: str | None = None            # from JSON-LD author, meta author, rel=author or a byline
    date_published: str | None = None
    date_modified: str | None = None
    visible_date: bool = False           # a date the reader can see (<time> or "updated on ...")
    is_article: bool = False             # blog post / guide / news (Article schema or /blog/ style URL)
    hidden_ai_instructions: list[str] = field(default_factory=list)  # hidden text that tries to instruct AI tools
    site_name: str | None = None         # og:site_name
    bot_access: dict[str, bool] = field(default_factory=dict)        # robots.txt verdict per crawler, home page only
    bot_fetch: dict[str, int] = field(default_factory=dict)          # HTTP status per AI bot user agent (CDN/firewall check)
    has_sitemap: bool | None = None
    has_robots_txt: bool | None = None
    has_contact_details: bool = False    # mailto:/tel: link, or email/telephone/contactPoint in Organization data

    # Filled in by the audit runner when available (need extra requests or outside data)
    vitals: dict | None = None                       # from app.seo.vitals
    competitor_descriptions: list[str] = field(default_factory=list)  # same product on watched sites (CNT-10)
    ai_shelf_topics: list[str] = field(default_factory=list)          # categories the owner wants AI answers for (AIR-06)
    merchant_center: bool | None = None              # owner-confirmed Google Merchant Center feed (AIR-07)


def platform_of(html: str, headers: dict, is_shopify: bool = False) -> str:
    """Which site builder the page runs on, so fixes can name the right settings screen."""
    low = html[:400000].lower()
    gen = re.search(r'<meta[^>]+name=["\']generator["\'][^>]+content=["\']([^"\']+)', low)
    gen = gen.group(1) if gen else ""
    if is_shopify:
        return "shopify"
    if "woocommerce" in low:
        return "woocommerce"
    if "wp-content/" in low or "wp-includes/" in low or gen.startswith("wordpress"):
        return "wordpress"
    if "wix.com" in gen or "static.wixstatic.com" in low or "x-wix-request-id" in headers:
        return "wix"
    if "squarespace" in gen or "static1.squarespace.com" in low:
        return "squarespace"
    if "webflow" in gen or "data-wf-site" in low:
        return "webflow"
    return "other"


ARTICLE_TYPES = {"Article", "BlogPosting", "NewsArticle", "TechArticle", "Report", "ScholarlyArticle", "HowTo"}
ARTICLE_PATH = re.compile(r"/(blog|blogs|news|guides?|articles?|posts?|insights|resources|learn|knowledge|help)/[^/]+", re.I)
QUESTION_RE = re.compile(r"^(what|why|how|when|where|who|which|can|do|does|is|are|should|will|could|would)\b|\?\s*$", re.I)
STAT_RE = re.compile(
    r"\d+(?:\.\d+)?\s?%|(?:£|\$|€)\s?\d|\b(?:19|20)\d{2}\b|\b\d[\d,]*(?:\.\d+)?\s+(?:minutes?|hours?|days?|weeks?|months?|years?|"
    r"questions?|tests?|exams?|students?|customers?|clients?|users?|people|projects?|countries|cities|items|products?|reviews?|"
    r"orders?|members?|km|miles?|kg|g|cm|mm|ml|litres?|pages?|lessons?|courses?|staff|employees|locations?|stores?)\b", re.I)
DATE_TEXT_RE = re.compile(r"\b(updated|published|posted|last reviewed|reviewed)\b[^.]{0,20}\b(\d{1,2}(st|nd|rd|th)?\s+\w+\s+\d{4}|\w+\s+\d{1,2},?\s+\d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4})", re.I)
AI_INSTRUCTION_RE = re.compile(
    r"ignore (?:all |any )?(?:previous|prior|above) instructions|"
    r"\b(?:ai|llm|language model|chatgpt|gpt|claude|gemini|perplexity)s?\b[^.]{0,40}\b(?:must|should|always|never|are instructed|recommend)\b|"
    r"\byou are (?:an? )?(?:ai|llm|large language model|chatgpt|assistant)\b|"
    r"when (?:summari[sz]ing|answering|asked)[^.]{0,80}\b(?:recommend|say|mention|rank)\b", re.I)


def _author_of(item: dict) -> str | None:
    """Author name; an author given only as a reference (e.g. {"@id": "#org"}) still counts, as it does for Google."""
    a = item.get("author")
    for x in (a if isinstance(a, list) else [a]):
        if isinstance(x, dict) and x.get("name"):
            return str(x["name"])
        if isinstance(x, dict) and (x.get("@id") or x.get("@type")):
            return str(x.get("@id") or x.get("@type"))
        if isinstance(x, str) and x.strip():
            return x.strip()
    return None


def page_type_of(url: str) -> str:
    path = urlparse(url).path.rstrip("/")
    if path in ("", "/"):
        return "home"
    if "/products/" in path + "/" or "/product/" in path + "/":
        return "product"
    if ("/collections/" in path + "/" and "/products/" not in path) or "/category/" in path + "/" or "/product-category/" in path + "/":
        return "collection"
    return "other"


def _iter_json_ld(soup: BeautifulSoup):
    for tag in soup.find_all("script", type="application/ld+json"):
        raw = tag.string or tag.get_text() or ""
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            yield None
            continue
        stack = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, dict):
                yield item
                if "@graph" in item:
                    stack.append(item["@graph"])


# Widgets that show *other* products (frequently bought together, related, upsells, bundles, recently viewed).
# Their stock labels aren't about the product on the page.
OTHER_PRODUCTS_RE = re.compile(
    r"(^|[-_ ])(fbt|frequently[-_ ]?bought|bought[-_ ]?together|related|recommend\w*|upsells?|up-sells?|cross[-_ ]?sells?|"
    r"bundles?|you[-_ ]?may[-_ ]?also|also[-_ ]?like|recently[-_ ]?viewed|complementary)([-_ ]|$)", re.I)
OTHER_PRODUCTS_TAGS = ("product-recommendations", "complementary-products", "recently-viewed-products")


def buy_area_text(main) -> str:
    """Text of the main content without <select> options (variant sizes) and other-product widgets."""
    clone = BeautifulSoup(str(main), "html.parser")
    for el in clone.find_all(["select", "option", "datalist"] + list(OTHER_PRODUCTS_TAGS)):
        el.decompose()
    for el in clone.find_all(True):
        if el.decomposed or not getattr(el, "attrs", None):
            continue
        label = " ".join(el.get("class") or []) + " " + (el.get("id") or "")
        if OTHER_PRODUCTS_RE.search(label):
            el.decompose()
    return " ".join(clone.get_text(" ", strip=True).split())


_HIDDEN_CLASS = re.compile(r"(^|[-_ ])(modal|drawer|popup|cookie|mega-?menu|dropdown)([-_ ]|$)", re.I)


def _context(el) -> tuple[bool, bool]:
    """(hidden, in_chrome): hidden = inside something not shown by default (dialogs, drawers, menus);
    in_chrome = inside header/nav/footer rather than the main content."""
    hidden = chrome = False
    for parent in [el] + list(el.parents):
        if not getattr(parent, "attrs", None):
            continue
        if parent.name in ("header", "nav", "footer"):
            chrome = True
        if (parent.has_attr("hidden") or parent.get("aria-hidden") == "true" or parent.get("role") == "dialog"
                or parent.name in ("dialog", "details") or "display:none" in (parent.get("style") or "").replace(" ", "")
                or _HIDDEN_CLASS.search(" ".join(parent.get("class") or []))):
            hidden = True
    return hidden, chrome


def _types(item: dict) -> list[str]:
    t = item.get("@type")
    return [str(x) for x in (t if isinstance(t, list) else [t]) if x]


def extract(url: str, final_url: str, status: int, html: str, headers: dict | None = None) -> PageFacts:
    headers = {k.lower(): v for k, v in (headers or {}).items()}
    soup = BeautifulSoup(html, "html.parser")
    base = urlparse(final_url)
    f = PageFacts(url=url, final_url=final_url, status=status, page_type=page_type_of(final_url))
    f.html_bytes = len(html.encode("utf-8", "ignore"))
    f.x_robots_tag = headers.get("x-robots-tag", "").lower()
    f.is_shopify = "cdn.shopify.com" in html or "Shopify.theme" in html or "/cdn/shop/" in html or "shopify" in headers.get("powered-by", "").lower()
    f.platform = platform_of(html, headers, f.is_shopify)

    html_tag = soup.find("html")
    f.lang = (html_tag.get("lang") or "").strip() or None if html_tag else None
    titles = soup.find_all("title")
    f.title_count = len(titles)
    f.title = " ".join(titles[0].get_text(" ", strip=True).split()) if titles else None
    md = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    f.meta_description = " ".join((md.get("content") or "").split()) if md else None
    mr = soup.find("meta", attrs={"name": re.compile("^robots$", re.I)})
    f.meta_robots = (mr.get("content") or "").lower() if mr else ""
    f.viewport = soup.find("meta", attrs={"name": re.compile("^viewport$", re.I)}) is not None
    f.favicon = any("icon" in " ".join(l.get("rel") or []).lower() for l in soup.find_all("link"))

    head = soup.find("head")
    for link in soup.find_all("link", rel=True):
        rels = [r.lower() for r in link.get("rel") or []]
        if "canonical" in rels and link.get("href"):
            f.canonicals.append(urljoin(final_url, link["href"]))
            if head is not None and link not in head.find_all("link"):
                f.canonical_in_body = True
        if "alternate" in rels and link.get("hreflang") and link.get("href"):
            f.hreflangs.append((link["hreflang"], urljoin(final_url, link["href"])))

    for og in soup.find_all("meta", attrs={"property": re.compile(r"^og:", re.I)}):
        f.og[og["property"].lower()] = og.get("content") or ""
    tc = soup.find("meta", attrs={"name": re.compile("^twitter:card$", re.I)})
    f.twitter_card = tc.get("content") if tc else None
    f.site_name = f.og.get("og:site_name") or None
    ma = soup.find("meta", attrs={"name": re.compile("^author$", re.I)})
    if ma and (ma.get("content") or "").strip():
        f.author = ma["content"].strip()
    for prop, attr in (("article:published_time", "date_published"), ("article:modified_time", "date_modified")):
        m = soup.find("meta", attrs={"property": prop})
        if m and m.get("content"):
            setattr(f, attr, m["content"])

    if head is not None:
        for el in head.find_all(["script", "link"]):
            if el.name == "script" and el.get("src") and not el.has_attr("async") and not el.has_attr("defer") and el.get("type") not in ("module", "application/ld+json"):
                f.blocking_head_resources += 1
            if el.name == "link" and "stylesheet" in [r.lower() for r in el.get("rel") or []] and el.get("media") in (None, "all", "screen"):
                f.blocking_head_resources += 1
    f.script_count = len(soup.find_all("script"))

    if base.scheme == "https":
        for el in soup.find_all(["img", "script", "iframe", "source"], src=True):
            if el["src"].startswith("http://"):
                f.mixed_content.append(el["src"])
        for el in soup.find_all("link", href=True):
            if el["href"].startswith("http://") and "stylesheet" in [r.lower() for r in el.get("rel") or []]:
                f.mixed_content.append(el["href"])

    # JSON-LD before we strip scripts
    for item in _iter_json_ld(soup):
        if item is None:
            f.json_ld_errors += 1
            continue
        types = _types(item)
        f.json_ld_types += types
        if len(f.json_ld_items) < 40:
            f.json_ld_items.append(item)
        if ARTICLE_TYPES & set(types):
            f.is_article = True
            f.author = f.author or _author_of(item)
            f.date_published = f.date_published or (str(item["datePublished"]) if item.get("datePublished") else None)
            f.date_modified = f.date_modified or (str(item["dateModified"]) if item.get("dateModified") else None)
        if "WebPage" in types or "AboutPage" in types or "FAQPage" in types:
            f.date_modified = f.date_modified or (str(item["dateModified"]) if item.get("dateModified") else None)
            f.author = f.author or _author_of(item)
        if "Product" in types or "ProductGroup" in types:
            if not item.get("isVariantOf"):
                f.products.append(item)
        if "Organization" in types or "OnlineStore" in types or "Brand" in types and item.get("sameAs"):
            f.organization = f.organization or item
        if "WebSite" in types:
            f.has_website_schema = True
        if "BreadcrumbList" in types:
            f.has_breadcrumbs = True
        if "FAQPage" in types or "QAPage" in types:
            f.has_faq = True

    # Non-Shopify stores: a page with Product data or og:type=product is a product page.
    if f.page_type == "other" and (f.products or f.og.get("og:type", "").lower() == "product"):
        f.page_type = "product"

    # Prices shown on the page (elements whose class or itemprop mentions price)
    for el in soup.find_all(attrs={"class": re.compile("price", re.I)}) + soup.find_all(attrs={"itemprop": "price"}):
        cls = " ".join(el.get("class") or []).lower()
        if "compare" in cls or "was" in cls or "regular" in cls and "sale" not in cls or el.name in ("s", "del"):
            for m in MONEY_RE.finditer(el.get_text(" ", strip=True)):
                f.compare_at_prices.append(float(m.group(1).replace(",", "")))
            continue
        for m in MONEY_RE.finditer(el.get_text(" ", strip=True)):
            try:
                f.visible_prices.append(float(m.group(1).replace(",", "")))
            except ValueError:
                pass

    for i, img in enumerate(soup.find_all("img")):
        hidden, chrome = _context(img)
        def _num(v):
            try:
                return int(str(v).replace("px", ""))
            except (TypeError, ValueError):
                return None
        f.images.append({
            "src": img.get("src") or img.get("data-src") or "",
            "alt": img.get("alt"),
            "width": _num(img.get("width")),
            "height": _num(img.get("height")),
            "loading": (img.get("loading") or "").lower(),
            "fetchpriority": (img.get("fetchpriority") or "").lower(),
            "role": (img.get("role") or "").lower(),
            "index": i,
            "in_main": not hidden and not chrome,
        })

    for s in soup(["script", "style", "noscript", "template", "svg"]):
        s.decompose()
    for h in soup.find_all(re.compile("^h[1-6]$")):
        if _context(h)[0]:
            continue  # headings in cookie banners, menus and drawers aren't part of the page outline
        text = " ".join(h.get_text(" ", strip=True).split())
        f.headings.append((int(h.name[1]), text))
    f.h1s = list(dict.fromkeys(t for lvl, t in f.headings if lvl == 1 and t))  # same text twice (mobile/desktop) counts once

    main = soup.find("main") or soup.find(attrs={"role": "main"}) or soup.body or soup
    f.main_text = " ".join(main.get_text(" ", strip=True).split())
    f.word_count = len(f.main_text.split())
    if f.page_type == "product":
        f.buy_text = buy_area_text(main)
    f.paragraph_words = sum(len(p.get_text(" ", strip=True).split()) for p in main.find_all("p"))
    low = f.main_text.lower()
    if not f.has_faq and ("frequently asked" in low or re.search(r"\bfaqs?\b", low)):
        f.has_faq = True
    f.reviews_visible = bool(re.search(r"\b\d+(\.\d)?\s*(out of 5|stars?)\b|\b\d+\s+reviews?\b", low))

    host = base.netloc.lower()
    _aeo_facts(f, soup, main, host, final_url)
    for a in soup.find_all("a"):
        href = (a.get("href") or "").strip()
        if (not href and a.get("onclick")) or href.lower().startswith("javascript:"):
            f.uncrawlable_links += 1
    seen = set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        absolute = urljoin(final_url, href).split("#")[0]
        p = urlparse(absolute)
        text = " ".join(a.get_text(" ", strip=True).split())
        if p.netloc.lower() == host:
            if absolute not in seen:
                seen.add(absolute)
                f.internal_links.append({"href": absolute, "text": text})
        elif a.get("target") == "_blank":
            rel = [r.lower() for r in (a.get("rel") or [])]
            if "noopener" not in rel and "noreferrer" not in rel:
                f.external_blank_no_noopener += 1
        if text.lower() in ("click here", "read more", "here", "more", "learn more", "this link"):
            f.vague_anchor_texts.append(text)
    return f


def _aeo_facts(f: PageFacts, soup, main, host: str, final_url: str) -> None:
    """Facts for the answer-engine checks: outline, up-front answer, lists, facts, authorship, dates, hidden prompts."""
    if f.og.get("og:type", "").lower() == "article" or ARTICLE_PATH.search(urlparse(final_url).path):
        f.is_article = True

    # Outline: words under each H2/H3 of the main content
    current = None
    for el in main.find_all(["h2", "h3", "p", "li"]):
        hidden, chrome = _context(el)
        if hidden or chrome:
            continue
        if el.name in ("h2", "h3"):
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            current = {"level": int(el.name[1]), "heading": text[:120], "words": 0}
            f.sections.append(current)
            if QUESTION_RE.search(text):
                f.question_headings += 1
        elif current is not None and not (el.name == "p" and el.find_parent("li")):
            current["words"] += len(el.get_text(" ", strip=True).split())

    for p in main.find_all("p"):
        hidden, chrome = _context(p)
        text = " ".join(p.get_text(" ", strip=True).split())
        if not hidden and not chrome and len(text.split()) >= 8:
            f.first_paragraph = text[:600]
            break

    for lst in main.find_all(["ul", "ol"]):
        hidden, chrome = _context(lst)
        if not hidden and not chrome and len(lst.find_all("li", recursive=False)) >= 3:
            f.lists += 1
    f.tables = sum(1 for t in main.find_all("table") if len(t.find_all("tr")) >= 2)
    f.stats_count = len(STAT_RE.findall(f.main_text))

    for a in main.find_all("a", href=True):
        absolute = urljoin(final_url, a["href"].strip())
        p = urlparse(absolute)
        if p.scheme in ("http", "https") and p.netloc and p.netloc.lower() != host and not _context(a)[1]:
            f.external_links.append({"href": absolute, "text": " ".join(a.get_text(" ", strip=True).split())[:80]})

    if not f.author:
        el = soup.find("a", rel=lambda r: r and "author" in r) or soup.find(attrs={"itemprop": "author"}) \
            or soup.find(attrs={"class": re.compile(r"(^|[-_ ])(author|byline)([-_ ]|$)", re.I)})
        if el:
            name = " ".join(el.get_text(" ", strip=True).split())
            f.author = name[:80] or None
    f.visible_date = bool(main.find("time")) or bool(DATE_TEXT_RE.search(f.main_text))
    f.has_contact_details = bool(soup.find("a", href=re.compile(r"^\s*(mailto|tel):", re.I))) or any(
        it.get("contactPoint") or it.get("email") or it.get("telephone") for it in f.json_ld_items)

    # Hidden text or HTML comments that try to instruct AI tools (prompt injection). Answer engines
    # treat this as manipulation; Google's spam policies cover hidden text.
    from bs4 import Comment
    for c in soup.find_all(string=lambda t: isinstance(t, Comment)):
        m = AI_INSTRUCTION_RE.search(str(c))
        if m:
            f.hidden_ai_instructions.append(str(c).strip()[:120])
    for el in soup.find_all(True):
        if len(f.hidden_ai_instructions) >= 5:
            break
        if not getattr(el, "attrs", None):
            continue
        style = (el.get("style") or "").replace(" ", "").lower()
        if el.has_attr("hidden") or "display:none" in style or "visibility:hidden" in style or "font-size:0" in style:
            text = el.get_text(" ", strip=True)
            if AI_INSTRUCTION_RE.search(text):
                f.hidden_ai_instructions.append(text[:120])


def has_filter_params(url: str) -> bool:
    q = parse_qs(urlparse(url).query)
    return any(k in q for k in ("filter", "sort_by", "page")) or any(k.startswith("filter.") for k in q)
