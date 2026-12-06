"""AI-search measurement: AI referrers, Shopify AI visits and sales, citation trend, Search Console, Bing."""

import json
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db
from app.fixes import shopify, store as fix_store
from app.intel import store as intel_store
from app.measure import bing, citations, google, referrers, service, shopify_ai, store
from tests.conftest import sign_in


# ---------------- which visits are AI ----------------

@pytest.mark.parametrize("value,label", [
    ("chatgpt.com", "ChatGPT"), ("https://chatgpt.com/", "ChatGPT"), ("chat.openai.com", "ChatGPT"),
    ("www.perplexity.ai", "Perplexity"), ("gemini.google.com", "Gemini"), ("copilot.microsoft.com", "Copilot"),
    ("claude.ai", "Claude"), ("com.openai.chatgpt", "ChatGPT"),
    ("google.com", None), ("bing.com", None), ("notperplexity.ai", None), ("", None), (None, None),
])
def test_ai_referrer_domains(value, label):
    assert referrers.from_domain(value) == label


def test_utm_and_landing_page_count_but_names_are_a_last_resort():
    assert referrers.classify(utm_source="chatgpt.com") == "ChatGPT"
    assert referrers.classify(landing_page="https://shop.co.uk/products/x?utm_source=chatgpt.com&utm_medium=referral") == "ChatGPT"
    assert referrers.classify(name="Perplexity") == "Perplexity"
    assert referrers.classify(domain="google.com", name="google") is None


# ---------------- Shopify: visits and sales ----------------

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)


def _row(source, name, domain, sessions, checkouts=0):
    # ShopifyQL returns every value as a string (checked on a real store).
    return {"referrer_source": source, "referrer_name": name, "referrer_domain": domain,
            "sessions": str(sessions), "sessions_that_completed_checkout": str(checkouts)}


CURRENT = [_row("direct", None, None, 400, 4), _row("search", "google", "google.com", 300, 6),
           _row("unknown", "chatgpt", "chatgpt.com", 40, 2), _row("unknown", None, "perplexity.ai", 10, 1),
           _row("social", "instagram", "instagram.com", 50, 0)]
PREVIOUS = [_row("direct", None, None, 380, 3), _row("unknown", "chatgpt", "chatgpt.com", 20, 0)]


def _order(days_ago, amount, last=None, first=None, ready=True, **extra):
    def visit(v):
        return None if v is None else {"source": "", "referrerUrl": v, "landingPage": "https://shop.co.uk/", "utmParameters": None}
    return {"createdAt": (NOW - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z"), "test": False, "cancelledAt": None,
            "currentTotalPriceSet": {"shopMoney": {"amount": str(amount), "currencyCode": "GBP"}},
            "customerJourneySummary": {"ready": ready, "firstVisit": visit(first), "lastVisit": visit(last)}, **extra}


ORDERS = [
    _order(2, 80, last="https://chatgpt.com/"),
    _order(3, 40, last="https://www.google.com/", first="https://www.perplexity.ai/search"),  # AI first, Google last: counts
    _order(4, 30, last="https://www.google.com/"),
    _order(5, 50, ready=False),
    _order(6, 999, last="https://chatgpt.com/", test=True),            # test orders are ignored
    _order(7, 999, last="https://chatgpt.com/", cancelledAt="2026-12-01T00:00:00Z"),
    _order(40, 60, last="https://chatgpt.com/"),                       # the 28 days before
]


def test_visits_and_sales_from_ai_are_split_by_assistant_and_compared():
    s = shopify_ai.summarise(CURRENT, PREVIOUS, ORDERS, now=NOW)
    assert s["sessions"]["total"] == 800 and s["sessions"]["ai"] == 50 and s["sessions"]["prev_ai"] == 20
    assert s["sessions"]["ai_share_pct"] == 6.2
    assert [(r["source"], r["sessions"], r["prev"]) for r in s["sessions"]["by_source"]] == [("ChatGPT", 40, 20), ("Perplexity", 10, 0)]
    assert s["conversion"] == {"ai": 6.0, "search": 2.0, "all": 1.62}
    o = s["orders"]
    assert (o["total"], o["ai"], o["unknown"], o["prev_ai"]) == (4, 2, 1, 1)
    assert o["revenue_ai"] == 120.0 and o["revenue_total"] == 200.0 and o["currency"] == "GBP"
    assert o["aov_ai"] == 60.0 and o["aov_other"] == 40.0
    assert [(b["source"], b["orders"]) for b in o["by_source"]] == [("ChatGPT", 1), ("Perplexity", 1)]


def test_missing_scopes_are_reported_not_guessed():
    assert shopify_ai.missing_scopes("read_products,write_products,write_files") == ["read_reports", "read_orders"]
    assert shopify_ai.missing_scopes("write_products,read_reports,write_orders") == []


class FakeAdmin:
    def __init__(self, fail_orders=False):
        self.queries = []
        self.fail_orders = fail_orders

    def run(self, query, variables=None):
        self.queries.append((query, variables))
        if "shopifyqlQuery" in query:
            rows = CURRENT if "UNTIL today" in variables["q"] else PREVIOUS
            return {"shopifyqlQuery": {"parseErrors": [], "tableData": {"columns": [], "rows": rows}}}
        if self.fail_orders:
            raise shopify.ShopifyError("Access denied for orders field.")
        return {"orders": {"nodes": ORDERS, "pageInfo": {"hasNextPage": False, "endCursor": None}}}


def test_collect_reads_both_periods_and_survives_a_refused_part():
    admin = FakeAdmin(fail_orders=True)
    out = shopify_ai.collect(admin, "read_products,read_reports,read_orders")
    qls = [v["q"] for q, v in admin.queries if "shopifyqlQuery" in q]
    assert "SINCE -28d UNTIL today" in qls[0] and "SINCE -56d UNTIL -29d" in qls[1]
    assert "human_or_bot_session = 'human'" in qls[0]
    assert out["sessions"]["ai"] == 50 and out["orders"] is None and out["has_sessions"]
    assert out["errors"] and "Orders" in out["errors"][0]


def test_collect_without_scopes_reads_nothing():
    admin = FakeAdmin()
    out = shopify_ai.collect(admin, "read_products,write_products")
    assert admin.queries == [] and out["missing_scopes"] == ["read_reports", "read_orders"] and not out["has_sessions"]


# ---------------- citation trend ----------------

def _run(engine_results):
    prompts = [{"prompt": f"q{i}", "results": res} for i, res in enumerate(engine_results)]
    return {"share": [{"domain": "acme.co.uk", "is_you": True, "share_pct": 0}], "prompts": prompts, "answers_checked": len(prompts)}


def test_citation_rate_per_engine_over_weeks():
    user = db.get_or_create_user("owner@acme.co.uk")
    week1 = _run([{"chatgpt": {"shown": True, "cited": [], "mentioned": ["acme.co.uk"]},
                   "google_ai_overview": {"shown": True, "cited": ["acme.co.uk"], "mentioned": []}},
                  {"chatgpt": {"shown": True, "cited": [], "mentioned": []},
                   "google_ai_overview": {"shown": False, "cited": [], "mentioned": []}}])
    week2 = _run([{"chatgpt": {"shown": True, "cited": ["acme.co.uk"], "mentioned": ["acme.co.uk"]},
                   "google_ai_overview": {"shown": True, "cited": ["acme.co.uk"], "mentioned": []}},
                  {"chatgpt": {"shown": True, "cited": ["acme.co.uk"], "mentioned": []}}])
    intel_store.add_ai_run(user["id"], week1)
    with db.session() as conn:  # make the first run a week older
        conn.execute("UPDATE ai_visibility_runs SET run_at = '2026-11-29T20:00:00+00:00'")
    intel_store.add_ai_run(user["id"], week2)
    t = citations.trend(user["id"])
    assert [p["overall"]["cited_pct"] for p in t["points"]] == [33, 100]  # 1 of 3 shown answers, then 3 of 3
    assert t["points"][0]["by_engine"]["chatgpt"] == {"answers": 2, "cited": 0, "named": 1, "cited_pct": 0, "named_pct": 50}
    assert t["cited_change"] == 67 and t["engines"] == ["chatgpt", "google_ai_overview"]
    assert t["engine_labels"]["google_ai_overview"] == "Google AI Overviews"


def test_no_runs_no_trend():
    user = db.get_or_create_user("owner@acme.co.uk")
    assert citations.trend(user["id"]) is None


# ---------------- Google Search Console ----------------

class FakeGoogle:
    def __init__(self):
        self.bodies = []
        self.token_forms = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.token_forms.append(form)
            if form.get("code") == "bad":
                return httpx.Response(400, json={"error": "invalid_grant"})
            out = {"access_token": f"g-access-{len(self.token_forms)}", "expires_in": 3599}
            if form["grant_type"] == "authorization_code":
                out["refresh_token"] = "g-refresh"
            return httpx.Response(200, json=out)
        assert request.headers["Authorization"].startswith("Bearer g-access")
        if request.url.path.endswith("/sites"):
            return httpx.Response(200, json={"siteEntry": [
                {"siteUrl": "sc-domain:acme.co.uk", "permissionLevel": "siteOwner"},
                {"siteUrl": "https://other.example/", "permissionLevel": "siteFullUser"},
                {"siteUrl": "https://nope.example/", "permissionLevel": "siteUnverifiedUser"}]})
        assert "/sites/sc-domain%3Aacme.co.uk/searchAnalytics/query" in str(request.url.raw_path, "ascii")
        body = json.loads(request.content)
        self.bodies.append(body)
        dims = body.get("dimensions")
        if not dims:
            current = body["endDate"] == "2026-12-03"
            return httpx.Response(200, json={"rows": [{"clicks": 120 if current else 100, "impressions": 4000 if current else 3000,
                                                       "ctr": 0.03, "position": 11.24}]})
        if dims == ["query"]:
            return httpx.Response(200, json={"rows": [
                {"keys": ["soy candles"], "clicks": 30, "impressions": 900, "ctr": 0.0333, "position": 6.1},
                {"keys": ["how long do soy candles burn"], "clicks": 4, "impressions": 300, "ctr": 0.0133, "position": 8.0}]})
        return httpx.Response(200, json={"rows": [{"keys": ["https://acme.co.uk/"], "clicks": 50, "impressions": 1000, "ctr": 0.05, "position": 4}]})


@pytest.fixture
def fake_google(monkeypatch):
    fake = FakeGoogle()
    monkeypatch.setattr(google, "TRANSPORT", httpx.MockTransport(fake.handler))
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "csecret")
    return fake


def test_periods_skip_googles_lag_and_compare_like_with_like():
    (s, e), (ps, pe) = google.periods(date(2026, 12, 6))
    assert (s, e, ps, pe) == ("2026-11-06", "2026-12-03", "2026-10-09", "2026-11-05")


def test_pick_site_prefers_the_domain_property():
    sites = ["https://www.acme.co.uk/", "sc-domain:acme.co.uk"]
    assert google.pick_site(sites, "acme.co.uk") == "sc-domain:acme.co.uk"
    assert google.pick_site(["https://www.acme.co.uk/"], "acme.co.uk") == "https://www.acme.co.uk/"
    assert google.pick_site(["https://other.example/"], "acme.co.uk") is None


def test_collect_search_console(fake_google, monkeypatch):
    class Day(date):
        @classmethod
        def today(cls):
            return date(2026, 12, 6)
    monkeypatch.setattr(google, "date", Day)
    out = google.collect("g-access-1", "sc-domain:acme.co.uk")
    assert out["totals"] == {"clicks": 120, "impressions": 4000, "ctr": 3.0, "position": 11.2}
    assert out["previous"]["clicks"] == 100
    assert [q["key"] for q in out["question_queries"]] == ["how long do soy candles burn"]
    assert all(b["type"] == "web" for b in fake_google.bodies)


def test_search_console_connect_flow(fake_google, monkeypatch):
    queued = []
    monkeypatch.setattr("app.tasks.enqueue", lambda *a, **k: queued.append(a) or True)
    user = db.get_or_create_user("owner@shop.co.uk")
    with db.session() as conn:
        conn.execute("UPDATE users SET store_url = 'https://acme.co.uk' WHERE id = ?", (user["id"],))
    with TestClient(__import__("app.main", fromlist=["app"]).app) as client:
        sign_in(client)
        r = client.get("/measure/google/connect", follow_redirects=False)
        assert r.status_code == 303 and "webmasters.readonly" in r.headers["location"] and "access_type=offline" in r.headers["location"]
        state = parse_qs(r.headers["location"].split("?", 1)[1])["state"][0]
        bad = client.get("/measure/google/callback?code=abc&state=wrong")
        assert bad.status_code == 400
        state = parse_qs(client.get("/measure/google/connect", follow_redirects=False).headers["location"].split("?", 1)[1])["state"][0]
        r = client.get(f"/measure/google/callback?code=abc&state={state}", follow_redirects=False)
        assert r.status_code == 303
    conn = store.connection(user["id"], "google")
    assert conn["site"] == "sc-domain:acme.co.uk" and conn["secret"] == "g-refresh"
    assert conn["sites"] == ["sc-domain:acme.co.uk", "https://other.example/"]
    with db.session() as c:  # stored encrypted, not in plain text
        raw = c.execute("SELECT secret, access_token FROM measure_connections").fetchone()
    assert "g-refresh" not in raw[0] and "g-access" not in raw[1]
    assert queued and queued[0][0] == "measure_refresh"


def test_expired_google_token_is_refreshed(fake_google):
    user = db.get_or_create_user("owner@shop.co.uk")
    store.save_connection(user["id"], "google", site="sc-domain:acme.co.uk", secret="g-refresh", access_token="old",
                          access_expires_at="2020-01-01T00:00:00+00:00", sites=["sc-domain:acme.co.uk"])
    tok = service.google_token(user["id"])
    assert tok.startswith("g-access") and fake_google.token_forms[-1]["grant_type"] == "refresh_token"
    assert store.connection(user["id"], "google")["access_token"] == tok


# ---------------- Bing ----------------

def _bing_handler(request: httpx.Request) -> httpx.Response:
    assert request.url.host == "ssl.bing.com" and request.url.path.endswith("/GetQueryStats")
    if request.url.params["apikey"] != "good":
        return httpx.Response(401, json={"Message": "Unauthorized"})
    week = 7 * 24 * 3600 * 1000
    base = 1764979200000  # 2025-12-06
    rows = []
    for i in range(8):
        rows.append({"Query": "soy candles", "Date": f"/Date({base - i * week})/", "Clicks": 10 if i < 4 else 5,
                     "Impressions": 100, "AvgImpressionPosition": 7.5, "AvgClickPosition": 6})
    rows.append({"Query": "fig candle", "Date": f"/Date({base})/", "Clicks": 3, "Impressions": 30, "AvgImpressionPosition": 9})
    return httpx.Response(200, json={"d": rows})


def test_bing_query_stats_compares_four_weeks(monkeypatch):
    monkeypatch.setattr(bing, "TRANSPORT", httpx.MockTransport(_bing_handler))
    rows = bing.query_stats("https://acme.co.uk/", "good")
    assert rows[0]["date"] == "2025-12-06"
    s = bing.summarise_queries(rows)
    assert s["totals"] == {"clicks": 43, "impressions": 430} and s["previous"] == {"clicks": 20, "impressions": 400}
    assert [q["key"] for q in s["queries"]] == ["soy candles", "fig candle"]
    with pytest.raises(bing.BingError):
        bing.query_stats("https://acme.co.uk/", "bad")


def test_bing_ai_csv_pages_and_queries():
    pages = bing.parse_ai_csv(b'\xef\xbb\xbfPage,Citations,Citation share\n"https://acme.co.uk/","1,234",5%\nhttps://acme.co.uk/faq,56,1%\n')
    assert pages["kind"] == "page" and pages["total"] == 1290 and pages["rows"][0]["key"] == "https://acme.co.uk/"
    queries = bing.parse_ai_csv("Grounding query;Citations\nbest soy candles uk;12\n")
    assert queries["kind"] == "query" and queries["rows"] == [{"key": "best soy candles uk", "citations": 12}]
    with pytest.raises(bing.BingError, match="no Citations column"):
        bing.parse_ai_csv("Query,Clicks\nx,1\n")


def test_bing_connect_checks_the_key(monkeypatch):
    monkeypatch.setattr(bing, "TRANSPORT", httpx.MockTransport(_bing_handler))
    monkeypatch.setattr("app.tasks.enqueue", lambda *a, **k: True)
    from app.main import app
    with TestClient(app) as client:
        sign_in(client)
        r = client.post("/measure/bing/connect", data={"site": "acme.co.uk", "api_key": "bad"})
        assert "accept that" in r.text and store.connection(db.get_or_create_user("owner@shop.co.uk")["id"], "bing") is None
        client.post("/measure/bing/connect", data={"site": "acme.co.uk", "api_key": "good"})
        r = client.post("/measure/bing/upload", files={"file": ("pages.csv", b"Page,Citations\nhttps://acme.co.uk/,7\n", "text/csv")})
        assert "7 citations in Microsoft AI answers" in r.text
    user = db.get_or_create_user("owner@shop.co.uk")
    conn = store.connection(user["id"], "bing")
    assert conn["site"] == "https://acme.co.uk/" and conn["secret"] == "good"


# ---------------- end to end: weekly job and the page ----------------

class ShopifyGraphQL:
    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if "shopifyqlQuery" in body["query"]:
            rows = CURRENT if "UNTIL today" in body["variables"]["q"] else PREVIOUS
            return httpx.Response(200, json={"data": {"shopifyqlQuery": {"parseErrors": [], "tableData": {"columns": [], "rows": rows}}}})
        return httpx.Response(200, json={"data": {"orders": {"nodes": ORDERS, "pageInfo": {"hasNextPage": False, "endCursor": None}}}})


def test_weekly_job_saves_snapshots_and_the_page_shows_them(monkeypatch):
    monkeypatch.setattr(shopify, "TRANSPORT", httpx.MockTransport(ShopifyGraphQL().handler))
    monkeypatch.setattr(shopify_ai, "datetime", type("D", (datetime,), {"now": classmethod(lambda cls, tz=None: NOW)}))
    monkeypatch.setattr(bing, "TRANSPORT", httpx.MockTransport(_bing_handler))
    user = db.get_or_create_user("owner@shop.co.uk")
    later = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    fix_store.save_connection(user["id"], "acme.myshopify.com", {"access_token": "tok", "access_expires_at": later,
                              "refresh_token": "r", "refresh_expires_at": later, "scopes": "read_products,read_orders,read_reports"},
                              {"name": "Acme", "currencyCode": "GBP"})
    store.save_connection(user["id"], "bing", site="https://acme.co.uk/", secret="good")
    from app import jobs
    queued = []
    monkeypatch.setattr("app.tasks.enqueue", lambda name, payload, **k: queued.append((name, payload)) or True)
    assert jobs.queue_measurements() == 1 and queued == [("measure_refresh", {"user_id": user["id"]})]
    out = service.refresh_all(db.get_user(user["id"]))
    assert out["shopify"]["sessions"]["ai"] == 50 and out["bing"]["totals"]["clicks"] == 43 and out["google"] is None
    assert store.latest(user["id"], "shopify_ai")["data"]["orders"]["ai"] == 2

    from app.main import app
    with TestClient(app) as client:
        sign_in(client)
        page = client.get("/results/ai").text
    assert "Visits and sales from AI assistants" in page and "ChatGPT" in page and "Perplexity" in page
    assert "£120" in page and "6.0%" in page
    assert "Bing clicks" in page and "soy candles" in page
    assert "Connect Search Console" not in page  # Google keys aren't set in tests
    assert "isn&#39;t switched on" in page or "isn't switched on" in page


def test_page_asks_old_connections_to_reconnect():
    user = db.get_or_create_user("owner@shop.co.uk")
    later = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    fix_store.save_connection(user["id"], "acme.myshopify.com", {"access_token": "tok", "access_expires_at": later,
                              "scopes": "read_products,write_products,write_files"})
    from app.main import app
    with TestClient(app) as client:
        sign_in(client)
        page = client.get("/results/ai").text
    assert "Connect again" in page and "/shopify/install?shop=acme.myshopify.com" in page


def test_page_needs_sign_in():
    from app.main import app
    with TestClient(app) as client:
        r = client.get("/results/ai", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
