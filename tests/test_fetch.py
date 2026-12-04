"""Polite fetching (app/fetch.py), store-owner signatures (app/crawl_access.py) and the DataForSEO
fallback for pages a store refuses (app/intel/onpage.py)."""

import base64
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from app import config, crawler, fetch
from app.intel import dataforseo, onpage
from app.seo import audit
from tests.conftest import FakeShop, sign_in

SIG_INPUT = 'sig1=("@authority" "signature-agent");created=1796000000;expires=4102444800;keyid="abc";alg="ed25519";tag="web-bot-auth"'
SIG = "sig1=:" + base64.b64encode(b"x" * 64).decode() + ":"


# ---------------- pacing ----------------

def test_refusals_slow_the_host_down_and_success_speeds_it_up_again(monkeypatch):
    monkeypatch.setattr(fetch, "BACKOFF_MIN", 3.0)
    monkeypatch.setattr(fetch, "COOLDOWN_SECONDS", 60.0)
    url = "https://shop.example/products/a"
    fetch.record(url, 429)
    assert fetch.host_state(url).delay == 3.0
    fetch.record(url, 429)
    assert fetch.host_state(url).delay == 6.0
    assert not fetch.cooling_down(url)
    fetch.record(url, 429)
    assert fetch.cooling_down(url)  # three refusals in a row: leave those pages alone for a while
    assert fetch.cooling_down("https://www.shop.example/products/b")  # www and bare domain are one site
    assert not fetch.cooling_down("https://shop.example/collections/all")  # other parts of the site stay open
    fetch.record(url, 200)
    assert fetch.host_state(url).refusals_in_row["products"] == 0 and fetch.host_state(url).delay < 12.0


def test_one_request_at_a_time_per_host():
    active, peak = [0], [0]
    lock = threading.Lock()

    def hit(_):
        with fetch.slot("https://one.example/x"):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            threading.Event().wait(0.02)
            with lock:
                active[0] -= 1

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(hit, range(6)))
    assert peak[0] == 1


def test_cache_only_inside_a_report_run():
    hits = []

    def handler(request):
        hits.append(str(request.url))
        return httpx.Response(200, text="<html></html>", headers={"content-type": "text/html"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    fetch.polite_get(client, "https://c.example/")
    fetch.polite_get(client, "https://c.example/")
    assert len(hits) == 2  # daily checks must see fresh pages
    with fetch.run_scope():
        fetch.polite_get(client, "https://c.example/a")
        fetch.polite_get(client, "https://c.example/a")
    assert len(hits) == 3  # one report: the crawler and the SEO audit share one download


def test_retries_stop_once_the_host_cools_down(monkeypatch):
    monkeypatch.setattr(fetch, "COOLDOWN_SECONDS", 60.0)
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(429, headers={"retry-after": "0"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    for _ in range(2):
        fetch.polite_get(client, "https://busy.example/p", retries=2)
    # 3 tries for the first page; then the host is cooling down and the second page isn't requested at all
    assert len(calls) == 3


def test_long_retry_after_is_not_waited_out_page_by_page():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(429, headers={"retry-after": "60"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert fetch.polite_get(client, "https://slow.example/p", retries=2).status_code == 429
    assert len(calls) == 1


# ---------------- signatures ----------------

_seen: dict = {}


def _handler(request):
    _seen.clear()
    _seen.update(request.headers)
    return httpx.Response(200)


def _sent_headers(client, url):
    client.get(url)
    return dict(_seen)


def test_owner_signature_only_for_that_domain_and_that_run():
    client = fetch.make_client(transport=httpx.MockTransport(_handler))
    assert "signature" not in _sent_headers(client, "https://www.mystore.co.uk/products/a")
    with fetch.run_scope(signatures={"www.mystore.co.uk": (SIG_INPUT, SIG)}):
        h = _sent_headers(client, "https://www.mystore.co.uk/products/a")
        assert h["signature-input"] == SIG_INPUT and h["signature"] == SIG
        assert h["signature-agent"] == '"https://shopify.com"'
        assert h["user-agent"] == config.USER_AGENT  # still our named bot, never a browser
        assert "signature" not in _sent_headers(client, "https://mystore.co.uk/")         # exact domain only
        assert "signature" not in _sent_headers(client, "https://rival.co.uk/products/a")  # never other stores


def test_signatures_reach_worker_threads_only_with_in_context():
    with fetch.run_scope(signatures={"a.example": (SIG_INPUT, SIG)}):
        with ThreadPoolExecutor(1) as pool:
            assert pool.submit(fetch.owner_signature, "a.example").result() is None
            assert pool.submit(fetch.in_context(fetch.owner_signature), "a.example").result() == (SIG_INPUT, SIG)


def test_env_signatures_for_operators_own_stores(monkeypatch):
    monkeypatch.setenv("CRAWL_SIGNATURES", '{"teamsupply.uk": {"signature_input": "%s", "signature": "%s"}}'
                       % (SIG_INPUT.replace('"', '\\"'), SIG))
    assert fetch.owner_signature("teamsupply.uk") == (SIG_INPUT, SIG)
    assert fetch.owner_signature("other.uk") is None


def test_signature_expiry():
    assert fetch.signature_expiry(SIG_INPUT) == 4102444800
    assert fetch.signature_expiry('sig1=("@authority")') is None


def test_web_bot_auth_signature_verifies(monkeypatch):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    seed = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
    key = fetch.BotKey(seed)
    h = key.sign_headers("shop.example", '"https://app.example"', now=1796000000)
    params = h["Signature-Input"].split("=", 1)[1]
    assert params.startswith('("@authority" "signature-agent");created=1796000000;expires=1796000060;')
    assert f'keyid="{key.keyid}"' in params and 'tag="web-bot-auth"' in params
    base = f'"@authority": shop.example\n"signature-agent": "https://app.example"\n"@signature-params": {params}'
    sig = base64.b64decode(h["Signature"].split(":")[1])
    Ed25519PublicKey.from_public_bytes(key.public).verify(sig, base.encode())  # raises if wrong
    assert len(key.keyid) == 43  # base64url SHA-256 (RFC 7638 thumbprint)


def test_bot_signs_only_when_key_set_and_app_is_public(monkeypatch):
    seed = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    monkeypatch.setattr(fetch, "_bot_key_loaded", False)
    monkeypatch.setenv("WEB_BOT_AUTH_KEY", seed)
    monkeypatch.setattr(config, "APP_URL", "http://localhost:8000")
    assert fetch.signing_headers("https://shop.example/")[1] is None  # a localhost key directory can't be checked
    monkeypatch.setattr(config, "APP_URL", "https://competitorwatch.example")
    extra, kind = fetch.signing_headers("https://shop.example/")
    assert kind == "bot" and extra["Signature-Agent"] == '"https://competitorwatch.example"'
    with fetch.run_scope(signatures={"shop.example": (SIG_INPUT, SIG)}):
        assert fetch.signing_headers("https://shop.example/")[1] == "owner"  # the owner's signature wins
    monkeypatch.setattr(fetch, "_bot_key_loaded", False)


def test_key_directory(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    monkeypatch.setattr(fetch, "_bot_key_loaded", False)
    monkeypatch.delenv("WEB_BOT_AUTH_KEY", raising=False)
    c = TestClient(app)
    assert c.get("/.well-known/http-message-signatures-directory").status_code == 404
    monkeypatch.setattr(fetch, "_bot_key_loaded", False)
    monkeypatch.setenv("WEB_BOT_AUTH_KEY", base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())
    r = c.get("/.well-known/http-message-signatures-directory")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/http-message-signatures-directory+json")
    assert r.json()["keys"][0]["kty"] == "OKP" and 'tag="http-message-signatures-directory"' in r.headers["signature-input"]
    monkeypatch.setattr(fetch, "_bot_key_loaded", False)


# ---------------- store owner signatures on the account page ----------------

def test_owner_saves_and_removes_a_signature():
    from fastapi.testclient import TestClient

    from app import crawl_access, db
    from app.main import app
    c = TestClient(app)
    sign_in(c)
    assert "Crawler access" in c.get("/account").text
    r = c.post("/account/crawler-access", data={"domain": "https://www.MyStore.co.uk/", "signature_input": "Signature-Input: " + SIG_INPUT,
                                                "signature": SIG}, follow_redirects=True)
    assert "www.mystore.co.uk" in r.text and SIG not in r.text  # the account page never shows the key itself
    user = db.get_or_create_user("owner@shop.co.uk")
    assert crawl_access.for_user(user["id"]) == {"www.mystore.co.uk": (SIG_INPUT, SIG)}
    assert crawl_access.for_user(None) == {}
    bad = c.post("/account/crawler-access", data={"domain": "x.co.uk", "signature_input": "hello", "signature": SIG})
    assert "Signature not saved" in bad.text
    c.post("/account/crawler-access/delete", data={"host": "www.mystore.co.uk"})
    assert crawl_access.for_user(user["id"]) == {}


def test_expired_signature_is_refused_and_ignored():
    from app import crawl_access, db
    user = db.get_or_create_user("a@b.co.uk")
    with pytest.raises(ValueError):
        crawl_access.save(user["id"], "a.co.uk", SIG_INPUT.replace("4102444800", "1000"), SIG)


# ---------------- DataForSEO fallback ----------------

def _fake_dataforseo(monkeypatch, html_by_url):
    calls = []

    def call(path, task, ttl=None):
        calls.append(path)
        if path == "on_page/instant_pages":
            ok = task["url"] in html_by_url
            return {"items": [{"status_code": 200 if ok else 403}], "_task_id": "t-" + task["url"]}
        if path == "on_page/raw_html":
            return {"items": {"html": html_by_url[task["id"][2:]]}}
        raise AssertionError(path)

    monkeypatch.setattr(onpage, "available", lambda: True)
    monkeypatch.setattr(dataforseo, "call", call)
    onpage.reset()
    return calls


def _refuse_products(monkeypatch):
    real = fetch.polite_get

    def polite_get(client, url, **kw):
        if "/products/" in url:
            return httpx.Response(429, request=httpx.Request("GET", url), headers={"retry-after": "0"}, text="local_rate_limited")
        return real(client, url, **kw)
    monkeypatch.setattr(fetch, "polite_get", polite_get)


def test_crawler_reads_refused_products_through_dataforseo(monkeypatch, shop):
    from tests.conftest import product_html
    shop.set_product("a", "Racket A", "100.00")
    shop.set_product("b", "Racket B", "120.00")
    _refuse_products(monkeypatch)
    calls = _fake_dataforseo(monkeypatch, {shop.url + "/products/a": product_html("Racket A", "100.00")})
    prof = crawler.site_profile(shop.url, limit=5, delay=0)
    by_url = {p["url"]: p for p in prof["sample_products"]}
    assert by_url[shop.url + "/products/a"]["price"] == 100.0
    assert by_url[shop.url + "/products/a"]["source"] == onpage.SOURCE  # labelled, not passed off as our own read
    assert prof["products_via_dataforseo"] == 1 and prof["products_refused"] == 1  # b: DataForSEO couldn't read it either
    assert calls.count("on_page/instant_pages") == 2


def test_no_fallback_when_robots_txt_shuts_out_dataforseo(monkeypatch):
    from urllib.robotparser import RobotFileParser
    rp = RobotFileParser()
    rp.parse(["User-agent: RSiteAuditor", "Disallow: /"])
    calls = _fake_dataforseo(monkeypatch, {"https://s.example/products/a": "<html></html>"})
    assert onpage.fetch_html("https://s.example/products/a", robots=rp) is None
    assert calls == []


def test_fallback_is_capped_per_site(monkeypatch):
    monkeypatch.setenv("ONPAGE_FALLBACK_MAX_PAGES", "1")
    _fake_dataforseo(monkeypatch, {"https://s.example/a": "<html>a</html>", "https://s.example/b": "<html>b</html>"})
    assert onpage.fetch_html("https://s.example/a")
    assert onpage.fetch_html("https://s.example/b") is None


def test_fallback_off_without_live_dataforseo():
    assert dataforseo.mode() == "off" and not onpage.available()
    assert onpage.fetch_html("https://s.example/a") is None


def test_seo_audit_uses_dataforseo_for_refused_product_pages(monkeypatch):
    from tests.conftest import product_html
    monkeypatch.setattr(audit, "RETRY_LATER", 0)
    shop = FakeShop()
    for h in ("a", "b"):
        shop.set_product(h, h.upper(), "10.00")
    try:
        _refuse_products(monkeypatch)
        _fake_dataforseo(monkeypatch, {shop.url + f"/products/{h}": product_html(h.upper(), "10.00") for h in ("a", "b")})
        out = audit.audit_site(shop.url, with_vitals=False, delay=0)
    finally:
        shop.close()
    prod = [p for p in out["pages"] if p["type"] == "product"]
    assert len(prod) == 1 and prod[0]["checked"] and prod[0]["source"] == onpage.SOURCE
    assert not out["partial"] and out["borrowed_pages"][0]["source"] == onpage.SOURCE
    from app import report_view
    v = report_view.build({"domain": "x", "you": {"domain": "x", "seo_audit": out}})
    assert v["audit"]["borrowed"] and not v["audit"]["partial"]


def test_cached_pages_still_served_while_the_store_cools_down(monkeypatch):
    monkeypatch.setattr(fetch, "COOLDOWN_SECONDS", 60.0)
    status = {"code": 200}

    def handler(request):
        return httpx.Response(status["code"], text="<html>home</html>", headers={"content-type": "text/html"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with fetch.run_scope():
        assert fetch.polite_get(client, "https://cool.example/").status_code == 200
        status["code"] = 429
        for _ in range(3):
            fetch.polite_get(client, "https://cool.example/products/x", retries=0)
        assert fetch.cooling_down("https://cool.example/products/y")
        # a product page the crawler already read is reused instead of being lost
        status["code"] = 200
        assert fetch.polite_get(client, "https://cool.example/").status_code == 200
        assert fetch.polite_get(client, "https://cool.example/products/z").headers.get("x-cw-not-sent") == "cooling-down"
        assert fetch.polite_get(client, "https://cool.example/collections/all").status_code == 200


def test_refused_home_page_is_read_via_dataforseo_before_choosing_pages(monkeypatch):
    from tests.conftest import product_html
    shop = FakeShop()
    shop.set_product("a", "A", "10.00")
    real = fetch.polite_get

    def polite_get(client, url, **kw):
        if url.rstrip("/") == shop.url or "/products/" in url:
            return httpx.Response(429, request=httpx.Request("GET", url), text="local_rate_limited")
        return real(client, url, **kw)
    try:
        monkeypatch.setattr(fetch, "polite_get", polite_get)
        home_html = shop.render("/")[0].replace("</head>", '<script src="https://cdn.shopify.com/x.js"></script></head>')
        _fake_dataforseo(monkeypatch, {shop.url + "/": home_html, shop.url + "/products/a": product_html("A", "10.00")})
        out = audit.audit_site(shop.url, with_vitals=False, delay=0)
    finally:
        shop.close()
    assert out["site_kind"] == "shop"
    assert out["pages"][0]["checked"] and out["pages"][0]["source"] == onpage.SOURCE
    assert any(p["type"] == "product" and p["checked"] for p in out["pages"])
    assert not out["partial"]
