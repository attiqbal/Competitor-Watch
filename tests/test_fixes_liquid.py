"""Render the Shopify theme app extension (shopify-app/.../seo-schema.liquid) with python-liquid and check
the JSON-LD it outputs is valid JSON with the fields Google needs. Shopify-only filters (json, image_url)
are stubbed; this checks our template logic and JSON, not Shopify's renderer."""

import json
import re
from pathlib import Path

import pytest

liquid = pytest.importorskip("liquid")

SRC = Path(__file__).resolve().parent.parent / "shopify-app/extensions/seo-schema/blocks/seo-schema.liquid"


def _env():
    env = liquid.Environment()
    env.filters["json"] = lambda ctx, left, *a, **k: json.dumps(left)
    env.filters["image_url"] = lambda ctx, left, *a, **k: "//cdn.shopify.com/s/files/" + str(left)
    return env


def render(page_type, settings=None, product=None):
    src = re.sub(r"\{% schema %\}.*?\{% endschema %\}", "", SRC.read_text(), flags=re.S)
    base = {"product": True, "breadcrumbs": True, "organization": True}
    ctx = {"request": {"page_type": page_type, "origin": "https://acmepadel.co.uk"}, "cart": {"currency": {"iso_code": "GBP"}},
           "shop": {"name": 'Acme "Padel"', "currency": "GBP"}, "routes": {"root_url": "/", "search_url": "/search"},
           "collection": {"title": "Padel", "url": "/collections/padel"}, "block": {"settings": {**base, **(settings or {})}},
           "product": product}
    out = _env().parse(src).render(ctx)
    return [json.loads(b) for b in re.findall(r'<script type="application/ld\+json">(.*?)</script>', out, re.S)]


PRODUCT = {
    "title": 'HEAD "Evo" Extreme', "url": "/products/evo", "description": "<p>Light racket.</p><p>Soft core.</p>",
    "images": ["evo.jpg", "evo-2.jpg"], "vendor": "HEAD",
    "selected_or_first_available_variant": {"sku": "EVO-1", "barcode": "5059000000001"},
    "metafields": {"reviews": {"rating": {"value": {"rating": "4.6", "scale_max": "5.0", "scale_min": "1.0"}}, "rating_count": {"value": 23}}},
    "variants": [{"url": "/products/evo?variant=1", "sku": "EVO-1", "title": "Black", "price": 8999, "available": True},
                 {"url": "/products/evo?variant=2", "sku": "", "title": "Red", "price": 9000, "available": False}],
}


def test_product_json_ld():
    [p] = render("product", {"ship_country": "gb", "ship_rate": 2.95, "return_days": 14, "return_fees": "FreeReturn",
                             "handling_min": 0, "handling_max": 1, "transit_min": 1, "transit_max": 3}, PRODUCT)
    assert p["@type"] == "Product" and p["name"] == 'HEAD "Evo" Extreme' and p["brand"]["name"] == "HEAD"
    assert p["description"] == "Light racket. Soft core." and p["gtin13"] == "5059000000001"
    assert p["image"][0].startswith("https://cdn.shopify.com/")
    assert p["aggregateRating"]["reviewCount"] == 23
    a, b = p["offers"]
    assert a["price"] == 89.99 and a["priceCurrency"] == "GBP" and a["availability"].endswith("InStock")
    assert b["availability"].endswith("OutOfStock") and "sku" not in b
    assert a["shippingDetails"]["shippingDestination"]["addressCountry"] == "GB"
    assert a["hasMerchantReturnPolicy"]["merchantReturnDays"] == 14


def test_product_without_optional_data():
    bare = {**PRODUCT, "description": "", "images": [], "vendor": "", "metafields": {},
            "selected_or_first_available_variant": {"sku": "", "barcode": "123"},
            "variants": [{"url": "/products/evo?variant=1", "sku": "", "title": "Default Title", "price": 1000, "available": True}]}
    [p] = render("product", {}, bare)
    assert set(p) == {"@context", "@type", "@id", "name", "url", "offers"}
    assert "name" not in p["offers"][0] and "shippingDetails" not in p["offers"][0]


def test_product_part_can_be_switched_off():
    assert render("product", {"product": False}, PRODUCT) == []


def test_home_and_collection():
    org, site = render("index", {"logo": "logo.png", "same_as": "https://instagram.com/acme\nnot a link\nhttps://facebook.com/acme"})[0]
    assert org["sameAs"] == ["https://instagram.com/acme", "https://facebook.com/acme"] and org["name"] == 'Acme "Padel"'
    assert site["potentialAction"]["target"]["urlTemplate"] == "https://acmepadel.co.uk/search?q={search_term_string}"
    [crumbs] = render("collection")
    assert crumbs["itemListElement"][1]["item"] == "https://acmepadel.co.uk/collections/padel"


def test_schema_block_is_valid_json():
    block = re.search(r"\{% schema %\}(.*?)\{% endschema %\}", SRC.read_text(), re.S).group(1)
    schema = json.loads(block)
    assert schema["target"] == "head" and len(schema["name"]) <= 25
    ids = [s["id"] for s in schema["settings"] if "id" in s]
    assert len(ids) == len(set(ids))
