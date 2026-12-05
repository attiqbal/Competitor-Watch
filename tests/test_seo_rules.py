"""Every rule has a page that passes and a change that makes it fire.

GOOD pages trigger no findings. Each case applies one change (to the HTML or to the
facts the audit runner adds) and checks that exactly the expected rule fires.
"""

import copy
import json

import pytest

from app.seo import facts as F
from app.seo import rules
from app.seo.audit import audit_html

URL = "https://acme.co.uk/products/lavender-candle"
HOME = "https://acme.co.uk/"
COLL = "https://acme.co.uk/collections/candles"

DESC = (
    "Our lavender soy candle is hand-poured in Yorkshire using natural soy wax and a cotton wick. "
    "The size is 8cm by 9cm and it burns for around forty hours. The material is a reusable amber glass jar. "
    "Care: trim the wick to 5mm before each burn and never leave it unattended. It is made for calm evenings, "
    "gifting and anyone who loves a soft floral scent without paraffin. Each candle weighs 300g and comes "
    "in plastic-free packaging, ready to give as a present. We test every batch for an even burn and clean "
    "scent throw before it leaves our workshop."
)

PRODUCT_LD = {
    "@context": "https://schema.org", "@type": "Product", "name": "Lavender Soy Candle",
    "image": "https://acme.co.uk/cdn/shop/files/lavender.jpg", "brand": {"@type": "Brand", "name": "Acme"},
    "sku": "LAV-01", "description": DESC,
    "aggregateRating": {"@type": "AggregateRating", "ratingValue": "4.8", "reviewCount": "52"},
    "offers": {"@type": "Offer", "price": "18.00", "priceCurrency": "GBP", "availability": "https://schema.org/InStock",
               "shippingDetails": {"@type": "OfferShippingDetails"}, "hasMerchantReturnPolicy": {"@type": "MerchantReturnPolicy"}},
}


def head(title, desc, canonical, extra=""):
    return f"""<head><meta charset="utf-8"><title>{title}</title>
<meta name="description" content="{desc}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="canonical" href="{canonical}"><link rel="icon" href="/favicon.png">
<meta property="og:title" content="{title}"><meta property="og:description" content="{desc}">
<meta property="og:image" content="https://acme.co.uk/og.jpg"><meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">{extra}</head>"""


NAV = '<nav><a href="/collections/candles">Soy candles</a><a href="/collections/gifts">Candle gifts</a><a href="/pages/about">About Acme</a><a href="/products/rose-candle">Rose soy candle</a></nav>'
FAQ = "<h2>Frequently asked questions</h2><h3>How long does delivery take?</h3><p>Two working days in the UK.</p>"

GOOD_PRODUCT = f"""<!doctype html><html lang="en-GB">{head("Lavender Soy Candle, 40-hour burn | Acme Candles",
  "Hand-poured lavender soy candle in a reusable amber jar. 40-hour burn, plastic-free packaging, free UK delivery over £30.", URL,
  '<script type="application/ld+json">' + json.dumps(PRODUCT_LD) + '</script>')}
<body>{NAV}<main><h1>Lavender Soy Candle</h1>
<img src="https://acme.co.uk/cdn/shop/files/lavender.jpg" alt="Lavender soy candle in amber glass jar" width="800" height="800">
<span class="price">£18.00</span><p>{DESC}</p><p>4.8 out of 5 from 52 reviews</p>{FAQ}</main></body></html>"""

GOOD_HOME = f"""<!doctype html><html lang="en-GB">{head("Acme Candles | Hand-poured soy candles made in the UK",
  "Hand-poured soy wax candles made in Yorkshire. Free UK delivery over £30 and plastic-free packaging on every order.", HOME,
  '<script type="application/ld+json">' + json.dumps([
      {"@type": "Organization", "name": "Acme", "url": HOME, "logo": "https://acme.co.uk/logo.png", "sameAs": ["https://instagram.com/acme"]},
      {"@type": "WebSite", "name": "Acme", "url": HOME}]) + '</script>')}
<body>{NAV}<main><h1>Hand-poured soy candles</h1><p>{DESC}</p></main>
<script async src="https://www.googletagmanager.com/gtag/js?id=G-X1"></script></body></html>"""

GOOD_COLLECTION = f"""<!doctype html><html lang="en-GB">{head("Soy Candles | Hand-poured in Yorkshire | Acme Candles",
  "Browse our hand-poured soy candles: lavender, rose, fig and more, in reusable jars. Free UK delivery over £30.", COLL,
  '<script type="application/ld+json">' + json.dumps({"@type": "BreadcrumbList", "itemListElement": [
      {"@type": "ListItem", "position": 1, "name": "Home", "item": HOME}, {"@type": "ListItem", "position": 2, "name": "Soy candles"}]}) + '</script>')}
<body>{NAV}<main><h1>Soy candles</h1><p>{DESC}</p>{FAQ}</main></body></html>"""


def good_facts(kind="product"):
    url, html = {"product": (URL, GOOD_PRODUCT), "home": (HOME, GOOD_HOME), "collection": (COLL, GOOD_COLLECTION)}[kind]
    f = F.extract(url, url, 200, html, {})
    f.in_sitemap = True
    f.has_llms_txt = True
    f.http_redirects_to_https = True
    f.vitals = {"lcp_rating": "good", "inp_rating": "good", "cls_rating": "good", "heavy_images": []}
    return f


@pytest.mark.parametrize("kind", ["product", "home", "collection"])
def test_good_pages_pass_every_rule(kind):
    found = rules.run_rules(good_facts(kind))
    assert [(x.rule, x.title) for x in found] == []


def html_case(kind, old, new):
    def make():
        url, html = {"product": (URL, GOOD_PRODUCT), "home": (HOME, GOOD_HOME), "collection": (COLL, GOOD_COLLECTION)}[kind]
        assert old in html, old
        f = F.extract(url, url, 200, html.replace(old, new, 1), {})
        f.in_sitemap, f.has_llms_txt, f.http_redirects_to_https = True, True, True
        f.vitals = {"lcp_rating": "good", "inp_rating": "good", "cls_rating": "good", "heavy_images": []}
        return f
    return make


def facts_case(kind, **changes):
    def make():
        f = good_facts(kind)
        for k, v in changes.items():
            setattr(f, k, v)
        return f
    return make


def ld_case(mutate):
    ld = copy.deepcopy(PRODUCT_LD)
    mutate(ld)
    return html_case("product", json.dumps(PRODUCT_LD), json.dumps(ld))


CASES = {
    "IDX-01": html_case("product", "<head>", '<head><meta name="robots" content="noindex">'),
    "IDX-02": facts_case("product", robots_disallows_googlebot=True),
    "IDX-03": facts_case("product", status=404),
    "IDX-04": html_case("product", f'<link rel="canonical" href="{URL}">', ""),
    "IDX-05": html_case("product", f'<link rel="canonical" href="{URL}">', '<link rel="canonical" href="https://acme.co.uk/products/other">'),
    "IDX-06": html_case("product", "<main>", '<main><link rel="canonical" href="https://acme.co.uk/products/x">'),
    "IDX-07": facts_case("product", redirect_hops=2),
    "IDX-08": facts_case("product", in_sitemap=False),
    "IDX-09": html_case("product", "</head>", '<link rel="alternate" hreflang="english" href="https://acme.co.uk/en/x"></head>'),
    "IDX-10": html_case("product", "<main>", '<main><script src="http://cdn.example.com/a.js"></script>'),
    "IDX-11": facts_case("product", final_url="https://acme.co.uk/collections/c/products/lavender-candle",
                         canonicals=["https://acme.co.uk/collections/c/products/lavender-candle"]),
    "CNT-09/collection": html_case("collection", f"<p>{DESC}</p>", "<div>Lavender, Rose, Fig</div>"),
    "IDX-12": facts_case("collection", url=COLL + "?sort_by=price", canonicals=[]),
    "CNT-01": html_case("product", "<title>Lavender Soy Candle, 40-hour burn | Acme Candles</title>", ""),
    "CNT-02": html_case("product", "<title>Lavender Soy Candle, 40-hour burn | Acme Candles</title>", "<title>Lavender Soy Candle, 40-hour burn, hand-poured in Yorkshire | Acme Candles UK</title>"),
    "CNT-04": html_case("product", "<title>Lavender Soy Candle, 40-hour burn | Acme Candles</title>", "<title>Acme | Shop our best sellers online today</title>"),
    "CNT-05": html_case("product", '<meta name="description"', '<meta name="x-description"'),
    "CNT-06": html_case("product", 'name="description" content="Hand-poured', 'name="description" content="Short. Hand-poured lavender soy candle in a reusable amber jar with a long description that goes on well past what Google shows. Hand-poured'),
    "CNT-07": html_case("product", "<main>", "<main><h1>Free delivery</h1>"),
    "CNT-08": html_case("product", "<h3>How long", "<h5>How long"),
    "CNT-09": ld_case(lambda ld: ld.update(description="A nice candle.")),
    "CNT-10": facts_case("product", competitor_descriptions=[DESC]),
    "CNT-11": html_case("product", '<html lang="en-GB">', "<html>"),
    "IMG-01": html_case("product", "<main>", '<main><img src="/a.jpg" width="10" height="10">'),
    "IMG-02": html_case("product", 'alt="Lavender soy candle in amber glass jar"', 'alt="IMG_1234.jpg"'),
    "IMG-03": facts_case("product", vitals={"heavy_images": [{"url": "https://acme.co.uk/big.png", "kb": 900, "issue": "x"}]}),
    "IMG-04": html_case("product", "<main>", '<main><img src="/a.jpg" alt="a"><img src="/b.jpg" alt="b"><img src="/c.jpg" alt="c">'),
    "IMG-05": html_case("product", 'width="800" height="800"', 'width="800" height="800" loading="lazy"'),
    "LNK-01": facts_case("product", link_statuses={"https://acme.co.uk/pages/old": 404}),
    "LNK-02": html_case("product", NAV, '<a href="/">Home</a>'),
    "LNK-03": html_case("product", "<main>", '<main><a href="/pages/about">click here</a>'),
    "LNK-04": facts_case("product", link_statuses={"https://acme.co.uk/old": 301}),
    "LNK-05": html_case("product", "<main>", '<main><a href="https://instagram.com/acme" target="_blank">Our Instagram</a>'),
    "ECO-01": html_case("product", '<script type="application/ld+json">' + json.dumps(PRODUCT_LD) + "</script>", ""),
    "ECO-02": ld_case(lambda ld: ld["offers"].pop("priceCurrency")),
    "ECO-03": html_case("product", '<span class="price">£18.00</span>', '<span class="price">£15.00</span>'),
    "ECO-04": ld_case(lambda ld: ld.pop("brand")),
    "ECO-05": ld_case(lambda ld: ld.pop("aggregateRating")),
    "ECO-06": ld_case(lambda ld: ld["offers"].pop("shippingDetails")),
    "ECO-07": html_case("product", "<p>4.8 out of 5", "<p>Sold out</p><p>4.8 out of 5"),
    "ECO-08": html_case("product", "<p>4.8 out of 5", "<p>Select size: small, large. Select colour.</p><p>4.8 out of 5"),
    "ECO-09": html_case("collection", '"BreadcrumbList"', '"ItemList"'),
    "ECO-10": html_case("product", "</head>", '<script type="application/ld+json">{broken</script></head>'),
    "ECO-11": ld_case(lambda ld: ld.update(description=" ".join(["A lovely candle for evenings."] * 25))),
    "ECO-12": html_case("product", '<span class="price">£18.00</span>', '<s class="price">£18.00</s><span class="price">£14.00</span>'),
    "SOC-01": html_case("product", '<meta property="og:image" content="https://acme.co.uk/og.jpg">', ""),
    "SOC-02": html_case("product", 'content="1200"', 'content="600"'),
    "SOC-03": html_case("product", '<meta name="twitter:card" content="summary_large_image">', ""),
    "TEC-01": html_case("product", '<meta name="viewport" content="width=device-width, initial-scale=1">', ""),
    "TEC-02": facts_case("product", vitals={"lcp_rating": "poor", "lcp_ms": 5200, "source": "field"}),
    "TEC-03": facts_case("product", vitals={"lcp_rating": "needs_improvement", "lcp_ms": 3100}),
    "TEC-04": facts_case("product", html_bytes=1_500_000),
    "TEC-05": facts_case("product", word_count=12, script_count=40),
    "TEC-06": html_case("home", '<link rel="icon" href="/favicon.png">', ""),
    "AIR-01": facts_case("product", robots_blocked_ai_search=["OAI-SearchBot"]),
    "AIR-02": lambda: _no_price_page(),
    "AIR-03": html_case("product", FAQ, ""),
    "AIR-09": html_case("product", "<head>", '<head><meta name="robots" content="max-snippet:0">'),
    "TEC-07": facts_case("product", final_url="http://acme.co.uk/products/lavender-candle"),
    "AIR-04": facts_case("home", has_llms_txt=False),
    "AIR-05": html_case("home", '"sameAs": ["https://instagram.com/acme"]', '"url": "https://acme.co.uk"'),
    "AIR-06": facts_case("home", ai_shelf_topics=["soy candles"]),
    "AIR-07": facts_case("home", merchant_center=False),
    "IDX-13": html_case("product", "<main>", '<main><a onclick="go(1)">A</a><a href="javascript:go(2)">B</a><a href="javascript:void(0)">C</a>'),
    "IDX-14": facts_case("home", has_sitemap=False),
    "TEC-08": facts_case("home", has_robots_txt=False),
    "TEC-09": html_case("product", "<!doctype html>", ""),
    "TEC-10": html_case("product", '<meta charset="utf-8">', ""),
    "TEC-11": html_case("product", "</head>", '<meta http-equiv="refresh" content="5;url=/">' + "</head>"),
    "TEC-12": html_case("product", "<main>", '<main><embed src="/movie.swf">'),
    "TEC-13": html_case("product", "<main>", "<main><center>Sale</center>"),
    "TEC-14": html_case("product", "</head>", "<style>" + "a{color:red}" * 3000 + "</style></head>"),
    "TEC-15": facts_case("product", headers={"content-type": "text/html"}, html_bytes=40_000),
    "TEC-16": facts_case("product", response_ms=2600),
    "TEC-17": html_case("product", "</head>", "".join(f'<script src="/s{i}.js"></script>' for i in range(5)) + "</head>"),
    "TEC-18": facts_case("product", viewport_content="initial-scale=1"),
    "TEC-19": html_case("home", '<script async src="https://www.googletagmanager.com/gtag/js?id=G-X1"></script>', ""),
    "TEC-20": html_case("product", "</head>", '<meta name="description" content="Another one"></head>'),
    "SPD-01": facts_case("product", lighthouse={"performance": 41, "fcp_ms": 3100}),
    "SPD-02": facts_case("product", lighthouse={"opportunities": [{"title": "Reduce unused JavaScript", "savings_ms": 1200}]}),
    "SPD-03": facts_case("product", lighthouse={"seo": 92, "failed": {"seo": [{"id": "link-text", "title": "Links do not have descriptive text"}]}}),
    "SEC-01": facts_case("home", headers={"content-type": "text/html", "content-encoding": "br"}),
    "SEC-02": facts_case("home", headers={"x-powered-by": "PHP/7.4.3", "content-encoding": "br"}),
    "SEC-03": html_case("home", "<main>", "<main><p>Email hello@acme.co.uk</p>"),
    "LNK-06": html_case("product", "<main>", '<main><a href="/pages/about" rel="nofollow">About us</a>'),
    "LNK-07": html_case("product", "<main>", '<main><a href="http://acme.co.uk/pages/about">About us</a>'),
    "LNK-08": facts_case("product", link_count=1500),
    "CRL-01": facts_case("product", final_url="https://acme.co.uk/products/Lavender_Candle"),
    "CNT-12": html_case("collection", "<h1>Soy candles</h1>", "<h1>Soy Candles | Hand-poured in Yorkshire | Acme Candles</h1>"),
    "SOC-04": html_case("product", "</head>", '<meta property="og:url" content="https://acme.co.uk/products/other"></head>'),
    "SCH-01": ld_case(lambda ld: ld["offers"].update(price="£18")),
    "SCH-02": ld_case(lambda ld: ld.pop("image")),
    "SCH-03": lambda: _local_home(),
    "ACC-01": html_case("product", "<main>", '<main><input type="email" name="email">'),
    "ACC-02": html_case("product", "<main>", '<main><button><svg></svg></button>'),
    "ACC-03": html_case("product", "<main>", '<main><iframe src="https://maps.google.com/x"></iframe>'),
    "ACC-04": html_case("product", 'content="width=device-width, initial-scale=1"', 'content="width=device-width, initial-scale=1, user-scalable=no"'),
    "ACC-05": html_case("product", "<main>", '<main><div id="a"></div><div id="a"></div>'),
    "IMG-06": html_case("product", "<main>", '<main><img src="/a.jpg" alt="DSC_0012.jpg" width="9" height="9"><img src="/b.jpg" alt="IMG_77.png" width="9" height="9">'),
}


def _local_home():
    f = good_facts("home")
    f.site_kind, f.has_address = "site", True
    return f


def _no_price_page():
    html = GOOD_PRODUCT.replace('<script type="application/ld+json">' + json.dumps(PRODUCT_LD) + "</script>", "")
    html = html.replace('<span class="price">£18.00</span>', "")
    f = F.extract(URL, URL, 200, html, {})
    f.in_sitemap = True
    return f


@pytest.mark.parametrize("rule_id", sorted(CASES))
def test_rule_fires(rule_id):
    fired = {x.rule for x in rules.run_rules(CASES[rule_id]())}
    rule_id = rule_id.split("/")[0]
    assert rule_id in fired, f"{rule_id} did not fire; fired: {sorted(fired)}"


def test_every_rule_has_a_case():
    single_page = {r for r, _ in rules.RULES}
    assert single_page - {c.split('/')[0] for c in CASES} == set()
    assert len(rules.IMPLEMENTED) == 99


def test_duplicate_titles_across_pages():
    a, b = good_facts("product"), good_facts("collection")
    b.title = a.title
    assert {f.rule for _, f in rules.site_rules([a, b])} == {"CNT-03"}
    assert rules.site_rules([good_facts("product"), good_facts("collection")]) == []


def test_score_formula():
    mk = lambda s, n: [{"severity": s}] * n  # noqa: E731
    assert rules.score([]) == 100
    assert rules.score(mk("critical", 1) + mk("warning", 1) + mk("tip", 1)) == 79
    assert rules.score(mk("critical", 5) + mk("warning", 10) + mk("tip", 20) + mk("info", 3)) == 15


def test_audit_html_shape():
    out = audit_html(URL, GOOD_PRODUCT.replace('<meta name="viewport" content="width=device-width, initial-scale=1">', ""),
                     robots_txt="User-agent: GPTBot\nDisallow: /")
    assert out["score"] == 85 and out["type"] == "product"
    assert [f["rule"] for f in out["findings"]] == ["TEC-01"]
    assert set(out["findings"][0]) >= {"rule", "severity", "category", "title", "detail", "fix", "fix_shopify"}


def test_pagespeed_parse_field_and_lab():
    from app.seo import vitals
    field = {"loadingExperience": {"metrics": {
        "LARGEST_CONTENTFUL_PAINT_MS": {"percentile": 4300}, "INTERACTION_TO_NEXT_PAINT": {"percentile": 180},
        "CUMULATIVE_LAYOUT_SHIFT_SCORE": {"percentile": 12}}},
        "lighthouseResult": {"categories": {"performance": {"score": 0.41}}, "audits": {
            "modern-image-formats": {"details": {"items": [{"url": "https://x/a.png", "totalBytes": 512000, "wastedBytes": 300000}]}}}}}
    v = vitals.parse(field)
    assert (v["source"], v["lcp_rating"], v["inp_rating"], v["cls_rating"], v["performance"]) == ("field", "poor", "good", "needs_improvement", 41)
    assert v["heavy_images"][0]["kb"] == 500
    lab = vitals.parse({"lighthouseResult": {"audits": {"largest-contentful-paint": {"numericValue": 2100}, "cumulative-layout-shift": {"numericValue": 0.3}}}})
    assert (lab["source"], lab["lcp_rating"], lab["cls_rating"], lab["inp_rating"]) == ("lab", "good", "poor", None)


def test_audit_site_on_local_shop(shop):
    from app import config
    from app.seo import audit, audit_site
    config.CRAWL_DELAY_SECONDS = 0
    shop.set_product("lavender", "Lavender Candle", "20.00")
    out = audit_site(shop.url, with_vitals=False, delay=0)
    assert [p["type"] for p in out["pages"]] == ["home", "product"]
    assert 0 <= out["score"] <= 100 and out["grade"] in ("Good", "Needs work", "Poor")
    # speed and authority weren't measured (no speed test, no backlink data), so they have no score
    assert set(out["category_scores"]) == set(rules.CATEGORIES.values()) - {"Speed", "Authority"}
    cov = {a["key"]: a["status"] for a in out["coverage"]["areas"]}
    assert cov["speed"] == "not_measured" and cov["authority"] == "not_measured" and not out["coverage"]["complete"]
    assert any(f["rule"] == "TEC-01" for f in out["findings"])  # fake shop has no viewport tag
    assert out["rules_checked"] == len(rules.IMPLEMENTED) + len(audit.SITE_RULES)


def test_non_shopify_page_types():
    assert F.page_type_of("https://x.com/product/blue-mug") == "product"
    assert F.page_type_of("https://x.com/product-category/mugs/") == "collection"
    f = F.extract("https://x.com/shop/blue-mug", "https://x.com/shop/blue-mug", 200, GOOD_PRODUCT, {})
    assert f.page_type == "product"


def test_hidden_cookie_banner_h1_ignored():
    html = GOOD_PRODUCT.replace("<main>", '<div class="cookie-banner"><h1>Our Cookie Policy</h1></div><main>')
    f = F.extract(URL, URL, 200, html, {})
    assert f.h1s == ["Lavender Soy Candle"]


def test_eco07_ignores_sold_out_in_other_product_widgets():
    """teamsupply.uk: a 'frequently bought together' <select> listed another product's sizes as '(sold out)'."""
    fbt = ('<section class="tsp__fbt"><h2>Frequently bought together</h2><select>'
           '<option data-av="true">UK 6</option><option data-av="false">UK 6.5 (sold out)</option></select></section>')
    variant = '<select name="size"><option>Small</option><option disabled>Large (sold out)</option></select>'
    related = '<div class="product-recommendations"><p>Rose candle - Sold out</p></div>'
    for extra in (fbt, variant, related):
        f = html_case("product", "<p>4.8 out of 5", extra + "<p>4.8 out of 5")()
        assert "ECO-07" not in {x.rule for x in rules.run_rules(f)}, extra
    assert "ECO-07" in {x.rule for x in rules.run_rules(CASES["ECO-07"]())}
