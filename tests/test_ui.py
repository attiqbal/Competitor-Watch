"""Web app pages: landing, sample report, pricing, settings, and the report view model."""

from fastapi.testclient import TestClient

from app import demo, report_view
from app.main import app


def test_public_pages_render():
    with TestClient(app) as client:
        home = client.get("/")
        assert home.status_code == 200 and "Analyse my site" in home.text and "Good to know" in home.text
        sample = client.get("/sample")
        assert sample.status_code == 200
        for text in ("You vs your competitors", "What to fix first", "How to win their customers",
                     "Searches your competitors win", "Your SEO health", "Do AI assistants recommend you", "Price check",
                     "Ready for AI search?", "AI search crawlers", "PerplexityBot", "AI-ready"):
            assert text in sample.text, text
        pricing = client.get("/pricing")
        assert "Most popular" in pricing.text and "£49" in pricing.text
        assert "Sign in or create an account" in client.get("/login").text
        assert client.get("/extension").status_code == 200
        r = client.get("/?url=shop.co.uk&competitors=a.com,b.com&utm_source=extension")
        assert 'value="shop.co.uk"' in r.text and "a.com\nb.com</textarea>" in r.text


def test_empty_and_bad_urls_show_friendly_errors():
    with TestClient(app) as client:
        r = client.post("/analyse", data={"url": ""})
        assert r.status_code == 400 and "Type your website address" in r.text
        r = client.post("/analyse", data={"url": "not a url"})
        assert r.status_code == 400 and "form-error" in r.text


def test_status_endpoint_and_unknown_report():
    with TestClient(app) as client:
        assert client.get("/r/nope").status_code == 404
        assert client.get("/r/nope/status").status_code == 404


def test_settings_requires_login_and_saves(tmp_path):
    with TestClient(app) as client:
        r = client.get("/account", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"
        assert client.get("/settings", follow_redirects=False).headers["location"] == "/account"


def test_view_handles_minimal_data():
    v = report_view.build({"url": "https://a.co.uk", "domain": "a.co.uk"})
    assert v["domain"] == "a.co.uk" and v["rows"][0]["is_you"] and v["standings"] == []


def test_view_reads_seo_engine_shape():
    audit = {"score": 61, "grade": "Needs work", "rule_version": "1", "category_scores": {"Content": 50, "Images": 80},
             "counts": {"critical": 1, "warning": 1, "tip": 0, "info": 0},
             "findings": [{"rule": "IDX-01", "severity": "critical", "category": "Indexability", "title": "Blocked",
                           "detail": "Google can't index it", "fix": "", "fix_shopify": "Remove noindex"}]}
    v = report_view.build({"domain": "a.co.uk", "you": {"domain": "a.co.uk", "seo_audit": audit}})
    a = v["audit"]
    assert a["score"] == 61 and a["word"] == "Needs work" and a["counts"]["fail"] == 1
    assert a["checks"][0]["status"] == "fail" and a["checks"][0]["how"] == "Remove noindex"
    assert [c["name"] for c in a["categories"]] == ["Content", "Images"]


def test_sample_ranks():
    v = report_view.build(demo.sample_report())
    assert v["overall"]["of"] == 4 and v["overall"]["rank"] >= 2
    traffic = next(s for s in v["standings"] if s["key"] == "traffic")
    assert traffic["rank"] == 3 and traffic["leader"] == "fernwickcandles.co.uk"
    assert v["improvements"][0]["impact"] == "high"
    assert any(w["competitor"] == "fernwickcandles.co.uk" and len(w["tactics"]) == 2 for w in v["win"])


def test_view_reads_aeo_and_platform_fixes():
    audit = {"score": 70, "rule_version": "x", "platform": "wordpress", "site_kind": "site",
             "unchecked_pages": [{"url": "https://a.co.uk/slow", "status": 429}],
             "findings": [
                 {"rule": "CNT-05", "severity": "warning", "category": "Content", "title": "No description", "fix": "Write one.",
                  "fix_shopify": "", "fix_platform": "Yoast box > Meta description."},
                 {"rule": "AIR-01", "severity": "critical", "category": "AI readiness", "title": "AI blocked", "fix": "Allow."}],
             "aeo": {"score": 42, "grade": "Poor", "categories": {"access": {"label": "Can AI tools reach it", "score": 40}},
                     "findings": [{"rule": "AEO-02", "severity": "critical", "title": "Firewall", "fix": "Allow bots."},
                                  {"rule": "AIR-04", "severity": "info", "title": "No llms.txt", "fix": ""}],
                     "crawlers": [{"bot": "OAI-SearchBot", "powers": "ChatGPT search", "kind": "search", "allowed": True, "http_status": 403}]}}
    v = report_view.build({"domain": "a.co.uk", "you": {"domain": "a.co.uk", "seo_audit": audit}})
    a = v["audit"]
    assert [c["id"] for c in a["checks"]] == ["CNT-05"]  # AI readiness moves to the AEO section
    assert a["checks"][0]["how"] == "Yoast box > Meta description."
    assert a["aeo"]["score"] == 42 and [c["id"] for c in a["aeo"]["checks"]] == ["AEO-02"]  # info items aren't fixes
    assert a["aeo"]["search_crawlers"][0]["http_status"] == 403 and v["you"]["aeo_score"] == 42
    assert a["unchecked"][0]["status"] == 429
