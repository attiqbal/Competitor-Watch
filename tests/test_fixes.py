"""One-click fixes: Shopify connect, drafts, apply/undo safety, paste-ready fixes, done-for-you, webhooks.

Shopify is replaced by FakeShopify, an httpx MockTransport that answers the same GraphQL operations
the app sends and keeps the store's state, so apply and undo are checked end to end.
"""

import base64
import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, db, plans, tasks
from app.fixes import drafts, engine, paste, shopify, store
from tests.conftest import sign_in

SHOP = "acme-padel.myshopify.com"


class FakeShopify:
    def __init__(self):
        self.shop = {"id": "gid://shopify/Shop/1", "name": "Acme Padel", "myshopifyDomain": SHOP, "currencyCode": "GBP",
                     "primaryDomain": {"url": "https://acmepadel.co.uk"}, "titleTag": None, "descriptionTag": None}
        self.products = {
            "gid://shopify/Product/1": {
                "id": "gid://shopify/Product/1", "title": "HEAD Evo Extreme 2026 Padel Racket for Intermediate and Advanced Players",
                "handle": "evo", "vendor": "HEAD", "productType": "Padel rackets", "onlineStoreUrl": "https://acmepadel.co.uk/products/evo",
                "description": "A light teardrop padel racket with a soft foam core. Good control for players moving up from beginner.",
                "seo": {"title": None, "description": None},
                "priceRangeV2": {"minVariantPrice": {"amount": "89.99", "currencyCode": "GBP"}, "maxVariantPrice": {"amount": "89.99", "currencyCode": "GBP"}},
                "media": {"nodes": [{"id": "gid://shopify/MediaImage/11", "alt": "", "image": {"url": "https://cdn.shopify.com/evo.jpg?v=1"}},
                                    {"id": "gid://shopify/MediaImage/12", "alt": "HEAD Evo Extreme, side view", "image": {"url": "https://cdn.shopify.com/evo2.jpg?v=1"}}]},
            },
            "gid://shopify/Product/2": {
                "id": "gid://shopify/Product/2", "title": "Padel Balls 3-Pack", "handle": "balls", "vendor": "HEAD", "productType": "Padel balls",
                "onlineStoreUrl": "https://acmepadel.co.uk/products/balls", "description": "Pressurised padel balls.",
                "seo": {"title": "Padel Balls 3-Pack | HEAD Tournament", "description": "HEAD tournament padel balls in a 3-ball can, pressurised for consistent bounce on indoor and outdoor courts."},
                "priceRangeV2": {"minVariantPrice": {"amount": "6.5", "currencyCode": "GBP"}, "maxVariantPrice": {"amount": "6.5", "currencyCode": "GBP"}},
                "media": {"nodes": [{"id": "gid://shopify/MediaImage/21", "alt": "HEAD padel balls", "image": {"url": "https://cdn.shopify.com/b.jpg"}}]},
            },
        }
        self.collections = {
            "gid://shopify/Collection/5": {
                "id": "gid://shopify/Collection/5", "title": "Padel", "handle": "padel", "descriptionHtml": "", "description": "",
                "seo": {"title": None, "description": None}, "productsCount": {"count": 2},
                "products": {"nodes": [{"title": "HEAD Evo Extreme", "vendor": "HEAD", "productType": "Padel rackets"},
                                       {"title": "Padel Balls 3-Pack", "vendor": "HEAD", "productType": "Padel balls"}]},
            },
            "gid://shopify/Collection/6": {
                "id": "gid://shopify/Collection/6", "title": "Home page", "handle": "frontpage", "descriptionHtml": "", "description": "",
                "seo": {"title": None, "description": None}, "productsCount": {"count": 0}, "products": {"nodes": []},
            },
        }
        self.calls: list[str] = []
        self.token_requests: list[dict] = []
        self.throttle_next = 0
        self.valid_tokens = {"tok-1"}

    def media(self, gid):
        for p in self.products.values():
            for m in p["media"]["nodes"]:
                if m["id"] == gid:
                    return m
        return None

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/admin/oauth/access_token":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.token_requests.append(form)
            n = len(self.token_requests)
            self.valid_tokens.add(f"tok-{n}")
            return httpx.Response(200, json={"access_token": f"tok-{n}", "scope": "read_products,write_products,write_files",
                                             "expires_in": 3600, "refresh_token": f"ref-{n}", "refresh_token_expires_in": 7776000})
        assert request.url.path == f"/admin/api/{config.SHOPIFY_API_VERSION}/graphql.json"
        if request.headers.get("X-Shopify-Access-Token") not in self.valid_tokens:
            return httpx.Response(401, json={"errors": "Invalid API key or access token"})
        if self.throttle_next:
            self.throttle_next -= 1
            return httpx.Response(200, json={"errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}],
                                             "extensions": {"cost": {"requestedQueryCost": 100, "throttleStatus": {"currentlyAvailable": 0, "restoreRate": 100}}}})
        body = json.loads(request.content)
        q, v = body["query"], body.get("variables") or {}
        op = re.search(r"(query|mutation) (\w+)", q).group(2)
        self.calls.append(op)
        return httpx.Response(200, json={"data": getattr(self, "op_" + op)(v)})

    # --- reads ---
    def op_ShopForFixes(self, v):
        return {"shop": json.loads(json.dumps(self.shop))}

    def _page(self, items):
        return {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": json.loads(json.dumps(items))}

    def op_ProductsForFixes(self, v):
        return {"products": self._page(list(self.products.values()))}

    def op_CollectionsForFixes(self, v):
        return {"collections": self._page(list(self.collections.values()))}

    def op_FixTarget(self, v):
        gid = v["id"]
        if gid in self.products:
            return {"node": {"id": gid, "seo": self.products[gid]["seo"]}}
        if gid in self.collections:
            c = self.collections[gid]
            return {"node": {"id": gid, "descriptionHtml": c["descriptionHtml"], "seo": c["seo"]}}
        m = self.media(gid)
        return {"node": {"id": gid, "alt": m["alt"]} if m else None}

    # --- writes ---
    def op_FixProductSeo(self, v):
        p = self.products[v["product"]["id"]]
        for k, val in v["product"]["seo"].items():
            p["seo"][k] = val or None
        return {"productUpdate": {"product": {"id": p["id"]}, "userErrors": []}}

    def op_FixCollection(self, v):
        c = self.collections[v["collection"]["id"]]
        for k, val in (v["collection"].get("seo") or {}).items():
            c["seo"][k] = val or None
        if "descriptionHtml" in v["collection"]:
            c["descriptionHtml"] = v["collection"]["descriptionHtml"]
        return {"collectionUpdate": {"collection": {"id": c["id"]}, "userErrors": []}}

    def op_FixImageAlt(self, v):
        for f in v["files"]:
            self.media(f["id"])["alt"] = f["alt"]
        return {"fileUpdate": {"files": [{"id": f["id"]} for f in v["files"]], "userErrors": []}}

    def op_FixHomeSeo(self, v):
        for m in v["metafields"]:
            self.shop["titleTag" if m["key"] == "title_tag" else "descriptionTag"] = {"value": m["value"]}
        return {"metafieldsSet": {"metafields": [{"id": "gid://shopify/Metafield/1"}], "userErrors": []}}

    def op_UndoHomeSeo(self, v):
        for m in v["metafields"]:
            self.shop["titleTag" if m["key"] == "title_tag" else "descriptionTag"] = None
        return {"metafieldsDelete": {"deletedMetafields": [{"key": m["key"]} for m in v["metafields"]], "userErrors": []}}


@pytest.fixture
def fake(monkeypatch):
    f = FakeShopify()
    monkeypatch.setattr(shopify, "TRANSPORT", httpx.MockTransport(f.handler))
    monkeypatch.setattr(config, "SHOPIFY_API_KEY", "key123")
    monkeypatch.setattr(config, "SHOPIFY_API_SECRET", "secret456")
    monkeypatch.setattr(engine, "check_schema_on_site", lambda *a, **k: False)
    monkeypatch.setattr(shopify.Admin, "__init__", _no_sleep_init(shopify.Admin.__init__))
    return f


def _no_sleep_init(orig):
    def init(self, *a, **k):
        k["sleep"] = lambda s: None
        orig(self, *a, **k)
    return init


@pytest.fixture
def client(monkeypatch):
    from app.main import app

    monkeypatch.setattr(config, "ENABLE_WORKERS", False)  # jobs run in the test via tasks.run_pending()
    with TestClient(app, base_url="http://localhost:8000") as c:
        yield c


def growth(monkeypatch, email="owner@shop.co.uk"):
    monkeypatch.setattr(plans, "COMPED_EMAILS", {email: "growth"})


def connect(user_id: int, expires_in: int = 3600):
    at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat(timespec="seconds")
    store.save_connection(user_id, SHOP, {"access_token": "tok-1", "access_expires_at": at, "refresh_token": "ref-1",
                                          "refresh_expires_at": "2099-01-01T00:00:00+00:00", "scopes": "read_products"},
                          {"name": "Acme Padel", "primaryDomain": {"url": "https://acmepadel.co.uk"}, "currencyCode": "GBP"})


def user_id(email="owner@shop.co.uk"):
    return db.get_or_create_user(email)["id"]


# ---------------- Shopify helpers ----------------

def test_clean_shop():
    assert shopify.clean_shop("Acme-Padel") == "acme-padel.myshopify.com"
    assert shopify.clean_shop("https://acme-padel.myshopify.com/admin/products") == SHOP
    assert shopify.clean_shop("acmepadel.co.uk") is None
    assert shopify.clean_shop("evil.com/x.myshopify.com") is None
    assert shopify.clean_shop("") is None


def test_callback_and_webhook_hmac(monkeypatch):
    monkeypatch.setattr(config, "SHOPIFY_API_SECRET", "hush")
    params = {"code": "abc", "shop": SHOP, "state": "s1", "timestamp": "1700000000"}
    msg = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    params["hmac"] = hmac.new(b"hush", msg.encode(), hashlib.sha256).hexdigest()
    assert shopify.valid_callback_hmac(params)
    assert not shopify.valid_callback_hmac({**params, "shop": "other.myshopify.com"})
    assert not shopify.valid_callback_hmac({k: v for k, v in params.items() if k != "hmac"})
    body = b'{"shop_domain":"x"}'
    sig = base64.b64encode(hmac.new(b"hush", body, hashlib.sha256).digest()).decode()
    assert shopify.valid_webhook_hmac(body, sig)
    assert not shopify.valid_webhook_hmac(body + b" ", sig)
    assert not shopify.valid_webhook_hmac(body, None)


def test_install_url_and_embed_link(monkeypatch):
    monkeypatch.setattr(config, "SHOPIFY_API_KEY", "key123")
    q = parse_qs(urlparse(shopify.install_url(SHOP, "st")).query)
    assert q["client_id"] == ["key123"] and q["state"] == ["st"] and q["redirect_uri"][0].endswith("/shopify/callback")
    assert "write_products" in q["scope"][0] and "grant_options[]" not in q
    e = parse_qs(urlparse(shopify.embed_activation_url(SHOP)).query)
    assert e["activateAppId"] == ["key123/seo-schema"] and e["context"] == ["apps"]


def test_token_exchange_asks_for_expiring_token(fake):
    t = shopify.exchange_code(SHOP, "code1")
    assert fake.token_requests[0]["expiring"] == "1" and fake.token_requests[0]["code"] == "code1"
    assert t["refresh_token"] == "ref-1" and t["access_expires_at"] and t["refresh_expires_at"]


def test_admin_retries_when_throttled_and_flags_lost_access(fake):
    fake.throttle_next = 2
    with shopify.Admin(SHOP, "tok-1") as a:
        assert shopify.read_shop(a)["name"] == "Acme Padel"
    with pytest.raises(shopify.NeedsReconnect):
        with shopify.Admin(SHOP, "wrong") as a:
            shopify.read_shop(a)


def test_tokens_are_encrypted_at_rest(fake):
    uid = user_id()
    connect(uid)
    with db.session() as conn:
        raw = conn.execute("SELECT access_token, refresh_token FROM shop_connections").fetchone()
    assert "tok-1" not in raw[0] and "ref-1" not in raw[1]
    assert store.connection_for(uid)["access_token"] == "tok-1"


def test_expired_token_is_refreshed_before_use(fake):
    uid = user_id()
    connect(uid, expires_in=-10)
    engine.scan(uid)
    assert fake.token_requests and fake.token_requests[0]["grant_type"] == "refresh_token"
    assert store.connection_for(uid)["access_token"] == "tok-1"  # refreshed token (fake numbers them from 1)


# ---------------- drafts ----------------

def test_text_helpers():
    assert drafts.fit("one two three four", 9) == "one two"
    assert drafts.fit("Rackets, balls & bags", 16) == "Rackets, balls"
    assert drafts.effective_title("Padel rackets", "Acme") == "Padel rackets – Acme"
    assert drafts.title_budget("Acme Padel") == 60 - len(" – Acme Padel")
    assert drafts.unsupported_claims("Free delivery on all orders", "We sell rackets") == ["delivery"]
    assert drafts.unsupported_claims("Free delivery over £50", "UK delivery, free over £50") == []
    assert "superlative" in drafts.unsupported_claims("The best padel racket", "")
    assert drafts.money("89.99", "GBP") == "£89.99" and drafts.money("6.5", "GBP") == "£6.50" and drafts.money("0", "GBP") is None


def test_rule_writers_stay_within_google_lengths():
    item = {"id": "1", "kind": "product", "name": "HEAD Evo Extreme 2026 Padel Racket for Intermediate and Advanced Players",
            "vendor": "HEAD", "type": "Padel rackets", "price_text": "£89.99", "description": "A light teardrop racket. Soft core."}
    out = drafts.write_listings([item], "Acme Padel", "UK delivery in 1-3 working days.")["1"]
    assert out["by"] == "rules"
    assert len(drafts.effective_title(out["title"], "Acme Padel")) <= 60
    assert drafts.DESC_MIN <= len(out["description"]) <= drafts.DESC_MAX
    assert "£89.99" in out["description"]
    intro = drafts.write_intros([{"id": "c", "name": "Padel", "product_names": ["HEAD Evo Extreme", "Padel Balls 3-Pack"],
                                  "brands": ["HEAD"], "types": ["Padel rackets", "Padel balls"], "count": 12}], "Acme Padel")["c"]
    assert intro["html"].startswith("<p>") and "HEAD Evo Extreme" in intro["html"] and "12 products" in intro["html"]
    alt = drafts.write_alts([{"id": "m", "name": "HEAD Evo", "position": 2}])["m"]
    assert alt == {"alt": "HEAD Evo, view 2", "by": "rules"}


def test_ai_drafts_with_made_up_claims_are_thrown_away(monkeypatch):
    monkeypatch.setattr(drafts.ai, "enabled", lambda: True)
    replies = {"items": [{"id": "1", "title": "HEAD Evo Extreme Padel Racket | Light Teardrop",
                          "description": "The best padel racket in the UK, with free next-day delivery on every order. Light and easy to control."}]}
    monkeypatch.setattr(drafts, "_ask", lambda prompt, schema: replies)
    item = {"id": "1", "kind": "product", "name": "HEAD Evo Extreme", "vendor": "HEAD", "description": "A light racket."}
    out = drafts.write_listings([item], "Acme Padel", "")["1"]
    assert out["title"] == "HEAD Evo Extreme Padel Racket | Light Teardrop"  # fine: kept
    assert "best" not in out["description"] and "delivery" not in out["description"]  # invented claims: replaced
    assert out["by"] == "rules"

    replies["items"][0]["description"] = "HEAD Evo Extreme padel racket: light teardrop shape for control. UK delivery in 1-3 working days."
    out = drafts.write_listings([item], "Acme Padel", "UK delivery in 1-3 working days")["1"]
    assert out["by"] == "ai" and "delivery" in out["description"]


def test_ai_failure_falls_back_to_rules(monkeypatch):
    monkeypatch.setattr(drafts.ai, "enabled", lambda: True)

    def boom(*a, **k):
        raise RuntimeError("API down")

    monkeypatch.setattr(drafts, "_ask", boom)
    out = drafts.write_listings([{"id": "1", "kind": "collection", "name": "Padel", "brands": ["HEAD"], "product_names": ["Evo"]}], "Acme", "")
    assert out["1"]["by"] == "rules" and out["1"]["description"]


# ---------------- planning ----------------

def test_plan_finds_the_right_fixes(fake):
    shop = fake.op_ShopForFixes({})["shop"]
    prods = fake.op_ProductsForFixes({})["products"]["nodes"]
    cols = [c for c in fake.op_CollectionsForFixes({})["collections"]["nodes"] if c["handle"] != "frontpage"]
    fixes = engine.plan_fixes(shop, prods, cols, facts="UK delivery in 1-3 working days.", schema_on_site=False)
    kinds = sorted((f["kind"], f["target_id"]) for f in fixes)
    assert ("product_seo", "gid://shopify/Product/1") in kinds
    assert ("product_seo", "gid://shopify/Product/2") not in kinds          # already has a good title + description
    assert ("image_alt", "gid://shopify/MediaImage/11") in kinds
    assert ("image_alt", "gid://shopify/MediaImage/12") not in kinds        # already has alt text
    assert ("collection_intro", "gid://shopify/Collection/5") in kinds
    assert ("collection_seo", "gid://shopify/Collection/5") in kinds
    assert ("home_seo", "gid://shopify/Shop/1") in kinds
    assert ("product_schema", "gid://shopify/Shop/1") in kinds
    evo = next(f for f in fixes if f["target_id"] == "gid://shopify/Product/1")
    assert set(evo["after"]) == {"title", "description"} and evo["before"] == {"title": "", "description": ""}
    assert "cuts it off" in evo["reason"]
    home = next(f for f in fixes if f["kind"] == "home_seo")
    assert "Acme Padel" in home["after"]["title"] and len(home["after"]["title"]) <= 60
    # already on the site: no Product data fix; open fixes are skipped
    again = engine.plan_fixes(shop, prods, cols, schema_on_site=True, skip={(f["kind"], f["target_id"]) for f in fixes})
    assert again == []


# ---------------- apply / undo ----------------

def _scan(uid):
    engine.scan(uid)
    return {(f["kind"], f["target_id"]): f for f in store.list_fixes(uid)}


def test_apply_writes_only_approved_fixes_and_undo_restores(fake):
    uid = user_id()
    connect(uid)
    fixes = _scan(uid)
    evo = fixes[("product_seo", "gid://shopify/Product/1")]
    alt = fixes[("image_alt", "gid://shopify/MediaImage/11")]
    intro = fixes[("collection_intro", "gid://shopify/Collection/5")]
    home = fixes[("home_seo", "gid://shopify/Shop/1")]
    assert all(f["status"] == "draft" for f in fixes.values())
    assert not any(op.startswith("Fix") and op != "FixTarget" for op in fake.calls)  # a scan never writes

    # not approved -> not applied
    engine.apply(uid, [evo["id"]])
    assert fake.products["gid://shopify/Product/1"]["seo"]["title"] is None

    for f in (evo, alt, intro, home):
        store.set_status(f["id"], "approved")
    result = engine.apply(uid, [evo["id"], alt["id"], intro["id"], home["id"]])
    assert result["applied"] == 4
    assert fake.products["gid://shopify/Product/1"]["seo"]["title"] == evo["after"]["title"]
    assert fake.media("gid://shopify/MediaImage/11")["alt"] == alt["after"]["alt"]
    assert fake.collections["gid://shopify/Collection/5"]["descriptionHtml"] == intro["after"]["description_html"]
    assert fake.shop["descriptionTag"]["value"] == home["after"]["description"]

    # applying twice does nothing
    assert engine.apply(uid, [evo["id"]]) == {}

    # undo puts the old values back
    for f in (evo, alt, intro, home):
        assert engine.revert(uid, f["id"]) == "reverted"
    assert fake.products["gid://shopify/Product/1"]["seo"] == {"title": None, "description": None}
    assert fake.media("gid://shopify/MediaImage/11")["alt"] == ""
    assert fake.collections["gid://shopify/Collection/5"]["descriptionHtml"] == ""
    assert fake.shop["titleTag"] is None and fake.shop["descriptionTag"] is None


def test_never_overwrites_the_owners_own_edits(fake):
    uid = user_id()
    connect(uid)
    fixes = _scan(uid)
    evo = fixes[("product_seo", "gid://shopify/Product/1")]
    alt = fixes[("image_alt", "gid://shopify/MediaImage/11")]

    # owner edits the product in Shopify after we drafted -> stale, untouched
    fake.products["gid://shopify/Product/1"]["seo"]["description"] = "Owner's own words."
    store.set_status(evo["id"], "approved")
    assert engine.apply(uid, [evo["id"]])["stale"] == 1
    assert fake.products["gid://shopify/Product/1"]["seo"]["description"] == "Owner's own words."
    assert store.get_fix(uid, evo["id"])["status"] == "stale"

    # owner edits after we applied -> undo refuses
    store.set_status(alt["id"], "approved")
    engine.apply(uid, [alt["id"]])
    fake.media("gid://shopify/MediaImage/11")["alt"] = "Owner's better alt"
    assert engine.revert(uid, alt["id"]) == "conflict"
    assert fake.media("gid://shopify/MediaImage/11")["alt"] == "Owner's better alt"


def test_rescan_does_not_duplicate_open_fixes(fake):
    uid = user_id()
    connect(uid)
    first = len(_scan(uid))
    engine.scan(uid)
    assert len(store.list_fixes(uid)) == first


def test_owner_edit_is_what_gets_applied(fake):
    uid = user_id()
    connect(uid)
    evo = _scan(uid)[("product_seo", "gid://shopify/Product/1")]
    store.edit_after(uid, evo["id"], {**evo["after"], "title": "My own title for the Evo"})
    store.set_status(evo["id"], "approved")
    engine.apply(uid, [evo["id"]])
    assert fake.products["gid://shopify/Product/1"]["seo"]["title"] == "My own title for the Evo"
    assert store.get_fix(uid, evo["id"])["drafted_by"] == "owner"


# ---------------- pages ----------------

def test_free_plan_sees_upsell_and_paste_fixes(client, fake):
    sign_in(client)
    r = client.get("/fixes")
    assert r.status_code == 200 and "Growth" in r.text and "Ready-to-paste fixes" in r.text
    r = client.get("/shopify/install?shop=acme-padel", follow_redirects=False)
    assert "Growth plan" in r.text


def test_connect_flow_end_to_end(client, fake, monkeypatch):
    growth(monkeypatch)
    sign_in(client)
    r = client.post("/fixes/connect", data={"shop": "acme-padel"}, follow_redirects=True)
    assert r.url.host == SHOP  # sent to Shopify's permission screen
    state = parse_qs(r.url.query.decode())["state"][0]
    params = {"code": "c0de", "shop": SHOP, "state": state, "timestamp": "1700000000"}
    msg = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    params["hmac"] = hmac.new(b"secret456", msg.encode(), hashlib.sha256).hexdigest()

    bad = client.get("/shopify/callback", params={**params, "state": "forged"})
    assert bad.status_code == 400

    # state was used up by the bad try; start again
    r = client.post("/fixes/connect", data={"shop": "acme-padel"}, follow_redirects=True)
    params["state"] = parse_qs(r.url.query.decode())["state"][0]
    msg = "&".join(f"{k}={v}" for k, v in sorted((k, v) for k, v in params.items() if k != "hmac"))
    params["hmac"] = hmac.new(b"secret456", msg.encode(), hashlib.sha256).hexdigest()
    r = client.get("/shopify/callback", params=params, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/fixes"
    conn = store.connection_for(user_id())
    assert conn["shop"] == SHOP and conn["shop_name"] == "Acme Padel" and conn["refresh_token"]

    tasks.run_pending()  # the scan job
    page = client.get("/fixes").text
    assert "Fixes to review" in page and "Product search listing" in page and "Image alt text" in page

    ids = [str(f["id"]) for f in store.list_fixes(user_id()) if f["kind"] == "image_alt"]
    client.post("/fixes/bulk", data={"action": "apply", "ids": ids})
    tasks.run_pending()
    assert fake.media("gid://shopify/MediaImage/11")["alt"]
    page = client.get("/fixes").text
    assert "Applied" in page and "Undo" in page
    client.post(f"/fixes/{ids[0]}/undo")
    assert fake.media("gid://shopify/MediaImage/11")["alt"] == ""


def test_product_schema_fix_opens_theme_editor(client, fake, monkeypatch):
    growth(monkeypatch)
    sign_in(client)
    uid = user_id()
    connect(uid)
    fix = _scan(uid)[("product_schema", "gid://shopify/Shop/1")]
    r = client.get(f"/fixes/{fix['id']}/switch-on", follow_redirects=False)
    assert r.status_code == 303 and "activateAppId=key123%2Fseo-schema" in r.headers["location"]
    monkeypatch.setattr(engine, "check_schema_on_site", lambda *a, **k: True)
    client.post(f"/fixes/{fix['id']}/switched-on")
    assert store.get_fix(uid, fix["id"])["status"] == "applied"


def test_other_users_cannot_touch_my_fixes(client, fake, monkeypatch):
    uid = user_id()
    connect(uid)
    evo = _scan(uid)[("product_seo", "gid://shopify/Product/1")]
    monkeypatch.setattr(plans, "COMPED_EMAILS", {"intruder@x.co.uk": "growth"})
    sign_in(client, "intruder@x.co.uk")
    client.post(f"/fixes/{evo['id']}/edit", data={"title": "pwned"})
    client.post("/fixes/bulk", data={"action": "apply", "ids": [str(evo["id"])]})
    tasks.run_pending()
    assert store.get_fix(uid, evo["id"])["after"]["title"] != "pwned"
    assert store.get_fix(uid, evo["id"])["status"] == "draft"


def test_done_for_you_request(client, monkeypatch):
    sign_in(client)
    sent = []
    monkeypatch.setattr("app.emailer.send", lambda to, subject, html: sent.append((to, subject)) or True)
    monkeypatch.setattr(config, "ADMIN_EMAILS", {"me@cw.co.uk"})
    r = client.post("/fixes/request", data={"site_url": "acmepadel.co.uk", "details": "Rewrite 40 product descriptions",
                                            "budget": "£150-£500", "platform": "Shopify"}, follow_redirects=True)
    assert "fixed price" in r.text
    assert store.list_requests()[0]["details"] == "Rewrite 40 product descriptions"
    assert sent and sent[0][0] == "me@cw.co.uk"


# ---------------- webhooks ----------------

def _signed(client, topic, payload, secret="secret456"):
    body = json.dumps(payload).encode()
    sig = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
    return client.post(f"/shopify/webhooks/{topic}", content=body,
                       headers={"X-Shopify-Hmac-Sha256": sig, "X-Shopify-Topic": topic.replace("-", "/"), "X-Shopify-Shop-Domain": SHOP,
                                "Content-Type": "application/json"})


def test_webhooks_check_signature_and_clean_up(client, fake):
    uid = user_id()
    connect(uid)
    _scan(uid)
    assert _signed(client, "app-uninstalled", {}, secret="wrong").status_code == 401
    assert store.connection_for(uid) is not None
    assert _signed(client, "app-uninstalled", {}).status_code == 200
    assert store.connection_for(uid) is None
    assert all(f["status"] == "dismissed" for f in store.list_fixes(uid))  # history kept, nothing left pending
    assert _signed(client, "shop-redact", {"shop_domain": SHOP}).status_code == 200
    assert store.list_fixes(uid) == []
    assert _signed(client, "customers-redact", {"shop_domain": SHOP}).status_code == 200


# ---------------- paste-ready fixes ----------------

PRODUCT_PAGE = """<html><head><title>Evo</title><meta name="generator" content="WordPress 6.8"></head>
<body><h1>HEAD Evo Extreme padel racket</h1><p>A light teardrop racket for improving players.</p>
<span class="price">£89.99</span><img src="/wp-content/uploads/evo.jpg"><img src="/wp-content/uploads/evo-2.jpg" alt="IMG_2041.jpg">
</body></html>"""


def test_paste_fixes_for_a_wordpress_product_page():
    from app.seo.audit import audit_html
    from app.seo.facts import extract

    url = "https://acmepadel.co.uk/product/evo/"
    result = audit_html(url, PRODUCT_PAGE)
    facts = extract(url, url, 200, PRODUCT_PAGE)
    facts.page_type = "product"
    out = paste.build(result, facts)
    by_rule = {x["rule"]: x for x in out["fixes"]}
    assert out["platform"] in ("wordpress", "woocommerce")
    assert "Yoast" in by_rule.get("CNT-02", by_rule.get("CNT-04", {"where": "Yoast"}))["where"]
    desc = next(x for x in out["fixes"] if x["title"] == "New meta description")
    assert drafts.DESC_MIN <= len(desc["code"]) <= drafts.DESC_MAX
    ld = by_rule["ECO-01"]["code"]
    data = json.loads(re.search(r"<script[^>]*>(.*)</script>", ld, re.S).group(1))
    assert data["name"] == "HEAD Evo Extreme padel racket" and data["offers"]["price"] == "89.99" and data["offers"]["priceCurrency"] == "GBP"
    assert data["sku"] == "REPLACE_SKU"
    alts = next(x for x in out["fixes"] if x["title"] == "Alt text for images")
    assert len(alts["rows"]) == 2 and alts["rows"][0]["alt"].startswith("HEAD Evo Extreme")


def test_paste_where_steps_cover_each_platform():
    for kind in paste.WHERE:
        for plat in ("wordpress", "woocommerce", "wix", "squarespace", "webflow", "shopify", "other", "unknown-cms"):
            assert paste.where(kind, plat)
