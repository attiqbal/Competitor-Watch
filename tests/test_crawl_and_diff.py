from app import crawler, db, diff, jobs
from tests.conftest import product_html


def test_parse_product_json_ld():
    snap = crawler.parse_page(product_html("Lavender Candle", "18.50"), "https://x/products/a", "product")
    assert snap["name"] == "Lavender Candle"
    assert snap["price"] == 18.5
    assert snap["currency"] == "GBP"
    assert snap["availability"] == "in stock"
    assert snap["meta_description"] == "Buy Lavender Candle"


def test_parse_product_meta_fallback():
    html = """<html><head><title>T</title>
    <meta property="og:price:amount" content="1,299.00"><meta property="og:price:currency" content="GBP">
    <meta property="og:title" content="Big Sofa"></head><body></body></html>"""
    snap = crawler.parse_page(html, "https://x/products/sofa", "product")
    assert snap["price"] == 1299.0 and snap["name"] == "Big Sofa"


def test_normalise_url():
    assert crawler.normalise_url("Example.co.uk/some/page") == "https://example.co.uk"
    assert crawler.domain_of("https://www.example.co.uk") == "example.co.uk"


def test_crawl_then_detect_changes(shop):
    shop.set_product("lavender", "Lavender Candle", "20.00")
    shop.set_product("rose", "Rose Candle", "22.00")
    cid = db.add_competitor(db.get_or_create_user("a@b.co")["id"], shop.url, "Acme")

    assert jobs.check_competitor(cid) == 0  # first run only records a baseline
    assert db.count_pages(cid) == 3

    shop.set_product("lavender", "Lavender Candle", "15.00")                    # price drop
    shop.set_product("rose", "Rose Candle", "22.00", stock="OutOfStock")        # stock change
    shop.set_product("vanilla", "Vanilla Candle", "19.00")                      # new product
    shop.home_title = "Acme Candles – Luxury candles, free UK delivery"         # SEO change
    n = jobs.check_competitor(cid)
    kinds = {c["kind"] for c in db.pending_changes(1)}
    assert {"price_drop", "stock_change", "new_product", "title_changed"} <= kinds, kinds
    assert n == len(db.pending_changes(1))
    summaries = " | ".join(c["summary"] for c in db.pending_changes(1))
    assert "£20 to £15 (-25%)" in summaries
    assert "Vanilla Candle at £19" in summaries

    del shop.products["rose"]
    jobs.check_competitor(cid)
    assert any(c["kind"] == "removed_product" for c in db.pending_changes(1))


def test_tracked_set_is_limited_but_new_products_still_found(shop):
    for i in range(10):
        shop.set_product(f"p{i}", f"Product {i}", "10.00")
    pages = crawler.crawl_competitor(shop.url, limit=3, delay=0)
    assert sum(1 for p in pages.values() if p["kind"] == "product") == 3
    shop.set_product("new", "Brand New", "9.00")
    pages2 = crawler.crawl_competitor(shop.url, previous=pages, limit=3, delay=0)
    changes = diff.compare(pages, pages2)
    assert [c["summary"] for c in changes if c["kind"] == "new_product"] == ["New product: Brand New at £9"]


def test_digest_without_ai_or_email(shop):
    shop.set_product("lavender", "Lavender Candle", "20.00")
    user = db.get_or_create_user("owner@shop.co.uk")
    cid = db.add_competitor(user["id"], shop.url, "Acme Candles")
    jobs.check_competitor(cid)
    shop.set_product("lavender", "Lavender Candle", "25.00")
    jobs.check_competitor(cid)
    digest_id = jobs.send_digest(db.get_user(user["id"]))
    d = db.get_digest(user["id"], digest_id)
    assert "1 competitor move worth a look this week" == d["subject"]  # a 25% price rise is important
    assert "Lavender Candle: price raised from £20 to £25 (+25%)" in d["html"]
    assert d["emailed"] == 0
    assert db.pending_changes(user["id"]) == []  # changes are marked as sent


def test_shopify_product_group_and_escaped_sitemap():
    # Shape seen on a real UK Shopify store (Dec 2026): ProductGroup with offers + hasVariant.
    html = """<html><head><title>Men&#39;s Wool Runners | Natural Grey</title>
    <meta property='og:price:amount' content='110.00'><meta property='og:price:currency' content='GBP'></head>
    <body><h1>Men's Wool Runner</h1><script type='application/ld+json'>
    {"@context":"https://schema.org/","@type":"ProductGroup","name":"Men's Wool Runner",
     "offers":{"@type":"Offer","priceCurrency":"GBP","price":110,"availability":"https://schema.org/InStock"},
     "hasVariant":[{"@type":"Product","url":"x?size=uk-7"},
       {"@type":"Product","name":"Size 8","offers":{"@type":"Offer","price":110,"priceCurrency":"GBP","availability":"https://schema.org/OutOfStock"}}]}
    </script><script type='application/ld+json'>{"aggregateRating":{"@type":"AggregateRating","ratingValue":"4.6"}}</script></body></html>"""
    snap = crawler.parse_page(html, "https://x/products/mens-wool-runners", "product")
    assert (snap["name"], snap["price"], snap["currency"], snap["availability"]) == ("Men's Wool Runner", 110.0, "GBP", "in stock")
    assert snap["title"] == "Men's Wool Runners | Natural Grey"

    xml = ('<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
           '<sitemap><loc>https://x.co.uk/sitemap_products_1.xml?from=1&amp;to=2</loc></sitemap></sitemapindex>')
    assert crawler._locs(xml) == ["https://x.co.uk/sitemap_products_1.xml?from=1&to=2"]
