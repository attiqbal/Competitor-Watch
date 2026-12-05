"""Ready-to-paste fixes for sites that aren't on Shopify (or Shopify owners who'd rather paste).

We read the page, run the same audit, and for each fixable finding produce:
- the exact text or code to paste (title, meta description, alt text, JSON-LD, tags), built from the
  page's own content, with REPLACE_... placeholders wherever we couldn't read a value
- where to paste it on the site's platform (WordPress/WooCommerce, Wix, Squarespace, Webflow, or plain HTML)

Nothing here changes the site: the owner copies and pastes.
"""

from __future__ import annotations

import html
import json
import re
from urllib.parse import urljoin, urlparse

from app.fixes import drafts
from app.seo import rules

PLATFORM_NAMES = {"wordpress": "WordPress", "woocommerce": "WooCommerce", "wix": "Wix", "squarespace": "Squarespace",
                  "webflow": "Webflow", "shopify": "Shopify", "other": "your site"}

# Where each kind of fix goes, per platform. Menu names as of December 2026; they move now and then.
WHERE = {
    "title": {
        "wordpress": "Edit the page > Yoast SEO or Rank Math box > SEO title. Without an SEO plugin, install Yoast SEO first.",
        "wix": "Pages & Menu > click ⋯ next to the page > SEO basics > Title tag.",
        "squarespace": "Pages > hover the page > gear icon > SEO > SEO title.",
        "webflow": "Pages panel > page settings (gear) > SEO settings > Title tag. Publish afterwards.",
        "shopify": "Edit the product/page > Search engine listing > Page title. Home: Online Store > Preferences.",
        "other": "Replace the text inside <title>…</title> in the page's <head>.",
    },
    "description": {
        "wordpress": "Edit the page > Yoast SEO or Rank Math box > Meta description.",
        "wix": "Pages & Menu > click ⋯ next to the page > SEO basics > Meta description.",
        "squarespace": "Pages > hover the page > gear icon > SEO > SEO description.",
        "webflow": "Pages panel > page settings (gear) > SEO settings > Meta description. Publish afterwards.",
        "shopify": "Edit the product/page > Search engine listing > Meta description. Home: Online Store > Preferences.",
        "other": "Add or replace <meta name=\"description\" content=\"…\"> in the page's <head>.",
    },
    "alt": {
        "wordpress": "Media > Library > click the image > Alternative Text. (Images already placed in a page may need updating in the block too.)",
        "wix": "Click the image in the editor > Settings > 'What's in the image? Tell Google'.",
        "squarespace": "Edit the image block > Content (or Design) > Image alt text. Older templates use the image's caption field.",
        "webflow": "Select the image > Settings panel (gear) > Alt text.",
        "shopify": "Products > open the product > click the image > Add alt text.",
        "other": "Add alt=\"…\" to each <img> tag.",
    },
    "head": {
        "wordpress": "Install a code plugin such as WPCode > Code Snippets > Add Snippet > 'Add Your Custom Code' > HTML snippet, "
                     "location 'Site Wide Header' (or limit it to this page). Yoast/Rank Math users: check they don't already output the same thing.",
        "wix": "For structured data: Pages & Menu > ⋯ next to the page > SEO > Advanced SEO > Structured data markup > Add new markup. "
               "For other tags: Settings > Custom code > Add custom code > Head.",
        "squarespace": "Page settings (gear) > Advanced > Page header code injection. Site-wide: Settings > Advanced > Code injection > Header. "
                       "Code injection needs a Core plan or higher.",
        "webflow": "Pages panel > page settings (gear) > Custom code > Inside <head> tag. Needs a paid site plan. Publish afterwards.",
        "shopify": "Prefer the Competitor Watch Shopify app's Product data embed (no code). Otherwise Online Store > Themes > Edit code > theme.liquid, before </head>.",
        "other": "Paste inside the page's <head>…</head>.",
    },
    "html_lang": {
        "wordpress": "Settings > General > Site Language sets it. If it's still wrong, your theme's header.php should use language_attributes().",
        "wix": "Settings > Language & region > Site language.",
        "squarespace": "Settings > Language & region > Site language.",
        "webflow": "Site settings > General > Localization (or SEO > Language code).",
        "shopify": "Settings > Languages: set the default language.",
        "other": "Change the opening <html> tag.",
    },
}


def where(kind: str, platform: str) -> str:
    plat = platform if platform in WHERE[kind] else ("wordpress" if platform == "woocommerce" else "other")
    return WHERE[kind][plat]


def _esc(v: str) -> str:
    return html.escape(v or "", quote=True)


def _site_name(f) -> str:
    if f.site_name:
        return f.site_name
    if f.organization and f.organization.get("name"):
        return str(f.organization["name"])
    host = urlparse(f.final_url).netloc.removeprefix("www.")
    return host.split(".")[0].replace("-", " ").title()


def _currency(f) -> str:
    cur = f.og.get("product:price:currency") or f.og.get("og:price:currency")
    if cur:
        return cur.upper()
    host = urlparse(f.final_url).netloc
    return "GBP" if host.endswith(".uk") else "EUR" if host.endswith((".ie", ".de", ".fr", ".nl", ".es", ".it")) else "REPLACE_CURRENCY"


def _abs(f, src: str | None) -> str | None:
    return urljoin(f.final_url, src) if src else None


def product_json_ld(f, description: str = "") -> str:
    name = f.h1s[0] if f.h1s else (f.og.get("og:title") or f.title or "REPLACE_PRODUCT_NAME")
    image = _abs(f, f.og.get("og:image") or next((i["src"] for i in f.images if i.get("src")), None)) or "REPLACE_IMAGE_URL"
    price = f.visible_prices[0] if f.visible_prices else None
    data = {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": name,
        "image": [image],
        "description": drafts.fit(f.meta_description or f.first_paragraph or description or "REPLACE_SHORT_DESCRIPTION", 300),
        "sku": "REPLACE_SKU",
        "brand": {"@type": "Brand", "name": "REPLACE_BRAND (the maker, e.g. HEAD)"},
        "offers": {
            "@type": "Offer",
            "url": f.final_url,
            "price": f"{price:.2f}" if price else "REPLACE_PRICE",
            "priceCurrency": _currency(f),
            "availability": "https://schema.org/InStock",
            "itemCondition": "https://schema.org/NewCondition",
        },
    }
    return _script(data)


def org_json_ld(f) -> str:
    p = urlparse(f.final_url)
    root = f"{p.scheme}://{p.netloc}/"
    name = _site_name(f)
    logo = _abs(f, next((i["src"] for i in f.images if "logo" in (i.get("src") or "").lower() or "logo" in (i.get("alt") or "").lower()), None)) or "REPLACE_LOGO_URL"
    data = [
        {"@context": "https://schema.org", "@type": "Organization", "name": name, "url": root, "logo": logo,
         "sameAs": ["REPLACE_WITH_YOUR_SOCIAL_PROFILE_URLS"]},
        {"@context": "https://schema.org", "@type": "WebSite", "name": name, "url": root},
    ]
    return "\n".join(_script(d) for d in data)


def _script(data: dict) -> str:
    return '<script type="application/ld+json">\n' + json.dumps(data, indent=2, ensure_ascii=False) + "\n</script>"


def og_tags(f, title: str, description: str) -> str:
    image = _abs(f, f.og.get("og:image") or next((i["src"] for i in f.images if i.get("src")), None)) or "REPLACE_IMAGE_URL_1200x630"
    return "\n".join([
        f'<meta property="og:type" content="{"product" if f.page_type == "product" else "website"}">',
        f'<meta property="og:title" content="{_esc(f.og.get("og:title") or title)}">',
        f'<meta property="og:description" content="{_esc(f.og.get("og:description") or description)}">',
        f'<meta property="og:url" content="{_esc(f.final_url)}">',
        f'<meta property="og:image" content="{_esc(image)}">',
        f'<meta property="og:site_name" content="{_esc(_site_name(f))}">',
    ])


def _body_text(f, heading: str) -> str:
    """Page text without the heading, for drafting when there's no meta description or first paragraph."""
    text = drafts.clean(f.main_text)
    if heading and text.startswith(heading):
        text = text[len(heading):].strip()
    return drafts.fit(text, 300)


def _item(rule_id: str, title: str, why: str, kind: str, platform: str, code: str = "", lang: str = "text",
          rows: list[dict] | None = None) -> dict:
    return {"rule": rule_id, "title": title, "why": why, "where": where(kind, platform), "code": code, "lang": lang, "rows": rows or []}


def build(result: dict, facts, facts_text: str = "") -> dict:
    """Paste-ready fixes for one audited page. `result` is audit_page()'s dict; `facts` its PageFacts."""
    platform = facts.platform or "other"
    findings = {x["rule"]: x for x in result.get("findings") or []}
    shop_name = _site_name(facts)
    kind = {"product": "product", "collection": "collection"}.get(facts.page_type, "page")
    name = facts.h1s[0] if facts.h1s else (facts.title or shop_name)
    item = {"id": "p", "kind": kind, "name": name, "description": facts.meta_description or facts.first_paragraph or _body_text(facts, name),
            "price_text": drafts.money(facts.visible_prices[0], _currency(facts)) if facts.visible_prices else None}
    listing = drafts.write_listings([item], shop_name, facts_text)["p"]
    title = listing["title"] if facts.page_type != "home" else drafts.fit(f"{listing['title']} | {shop_name}", drafts.TITLE_MAX)
    out: list[dict] = []

    if "CNT-01" in findings or "CNT-02" in findings or "CNT-04" in findings:
        x = findings.get("CNT-01") or findings.get("CNT-02") or findings["CNT-04"]
        out.append(_item(x["rule"], "New page title", x["detail"], "title", platform, title))
    if "CNT-05" in findings or "CNT-06" in findings:
        x = findings.get("CNT-05") or findings["CNT-06"]
        out.append(_item(x["rule"], "New meta description", x["detail"], "description", platform, listing["description"]))
    alt_rules = [r for r in ("IMG-01", "IMG-02", "IMG-06") if r in findings]
    if alt_rules:
        imgs = [i for i in facts.images if i.get("role") != "presentation" and (i.get("alt") is None or not i["alt"].strip()
                or re.search(r"\.(jpe?g|png|webp|gif)$", i["alt"].strip(), re.I))][:20]
        rows = [{"image": _abs(facts, i["src"]), "alt": drafts.rule_alt({"name": name, "position": n})} for n, i in enumerate(imgs, start=1)]
        out.append(_item(alt_rules[0], "Alt text for images", findings[alt_rules[0]]["detail"]
                         + " Our suggestions use the page's heading; change each to say what the image actually shows.",
                         "alt", platform, rows=rows))
    if "ECO-01" in findings and facts.page_type == "product":
        out.append(_item("ECO-01", "Product data for Google (JSON-LD)", findings["ECO-01"]["detail"]
                         + " Replace every REPLACE_… value, then test the page in Google's Rich Results Test.",
                         "head", platform, product_json_ld(facts, _body_text(facts, name)), "html"))
    if "ECO-09" in findings and facts.page_type == "home":
        out.append(_item("ECO-09", "Organization and WebSite data (JSON-LD)", findings["ECO-09"]["detail"],
                         "head", platform, org_json_ld(facts), "html"))
    if "IDX-04" in findings:
        url = facts.final_url.split("?")[0].split("#")[0]
        out.append(_item("IDX-04", "Canonical link", findings["IDX-04"]["detail"], "head", platform,
                         f'<link rel="canonical" href="{_esc(url)}">', "html"))
    if "SOC-01" in findings:
        out.append(_item("SOC-01", "Social sharing tags", findings["SOC-01"]["detail"], "head", platform,
                         og_tags(facts, title, listing["description"]), "html"))
    if "SOC-03" in findings:
        out.append(_item("SOC-03", "X (Twitter) card tag", findings["SOC-03"]["detail"], "head", platform,
                         '<meta name="twitter:card" content="summary_large_image">', "html"))
    lang_finding = next((x for x in findings.values() if x["rule"] == "CNT-11"), None)
    if lang_finding:
        out.append(_item("CNT-11", "Page language", lang_finding["detail"], "html_lang", platform, '<html lang="en-GB">', "html"))

    covered = {i["rule"] for i in out} | set(alt_rules) | {"CNT-01", "CNT-02", "CNT-04", "CNT-05", "CNT-06"} & set(findings)
    others = [{"rule": x["rule"], "title": x["title"], "fix": x["fix"], "platform_fix": x.get("fix_platform") or rules.platform_fix(x, platform)}
              for x in result.get("findings") or [] if x["rule"] not in covered and x["severity"] in ("critical", "warning")]
    return {"url": facts.final_url, "platform": platform, "platform_name": PLATFORM_NAMES.get(platform, "your site"),
            "page_type": facts.page_type, "score": result.get("score"), "fixes": out, "other_issues": others[:10],
            "drafted_by": listing["by"]}


def for_url(url: str, facts_text: str = "") -> dict:
    """Fetch and audit one page, then build its paste-ready fixes."""
    from app.seo.audit import audit_page

    result = audit_page(url, check_links=False)
    f = result.pop("_facts")
    if not result.get("checked"):
        return {"url": url, "error": result.get("note") or "We couldn't read that page.", "fixes": [], "other_issues": []}
    return build(result, f, facts_text)
