"""Public-launch pages: legal pages, contact, robots/sitemap, 404 page, unsubscribe, launch checklist."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import config, db, emailer, jobs, legal
from app.main import app
from tests.conftest import sign_in

HTML = {"accept": "text/html"}


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def test_legal_pages_show_operator_details(client, monkeypatch):
    monkeypatch.setattr(config, "COMPANY_NAME", "Example Trading Ltd")
    monkeypatch.setattr(config, "COMPANY_ADDRESS", "1 High Street, London")
    monkeypatch.setattr(config, "SUPPORT_EMAIL", "help@example.co.uk")
    for path in ("/privacy", "/terms", "/contact"):
        r = client.get(path)
        assert r.status_code == 200
        assert "Example Trading Ltd" in r.text and "1 High Street, London" in r.text
    assert "help@example.co.uk" in client.get("/contact").text
    assert "cw_session" in client.get("/privacy").text


def test_legal_pages_work_without_operator_details(client):
    r = client.get("/privacy")
    assert r.status_code == 200 and "details coming soon" in r.text
    assert "being set up" in client.get("/contact").text


def test_footer_links_legal_pages(client):
    page = client.get("/").text
    for path in ("/privacy", "/terms", "/contact"):
        assert f'href="{path}"' in page


def test_robots_and_sitemap(client, monkeypatch):
    robots = client.get("/robots.txt").text
    assert "Disallow: /r/" in robots and "Disallow: /admin" in robots
    xml = client.get("/sitemap.xml")
    assert xml.headers["content-type"].startswith("application/xml")
    assert "/privacy</loc>" in xml.text and "/r/" not in xml.text


def test_private_pages_are_noindex(client):
    assert 'name="robots" content="noindex"' not in client.get("/pricing").text
    assert 'name="robots" content="noindex"' in client.get("/login").text


def test_friendly_404_for_browsers_json_for_api(client):
    r = client.get("/no-such-page", headers=HTML)
    assert r.status_code == 404 and "Page not found" in r.text
    r = client.get("/no-such-page")
    assert r.status_code == 404 and r.json() == {"detail": "Not Found"}


def test_signed_out_redirect_still_works(client):
    r = client.get("/dashboard", headers=HTML, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_unsubscribe_one_click_and_page(client):
    user = db.get_or_create_user("owner@shop.co.uk")
    url = legal.unsubscribe_url(user["id"]).split("8000", 1)[-1]
    assert "Unsubscribe" in client.get(url, headers=HTML).text
    # RFC 8058 one-click: a mail provider posts from its own servers, with no Origin header.
    r = client.post(url, data={"List-Unsubscribe": "One-Click"})
    assert r.status_code == 200
    assert db.get_user(user["id"])["digest_enabled"] == 0
    assert "already unsubscribed" in client.get(url, headers=HTML).text


def test_unsubscribe_rejects_forged_token(client):
    assert client.post("/unsubscribe/123.forged").status_code == 404
    assert client.get("/unsubscribe/123.forged", headers=HTML).status_code == 404


def test_digest_email_carries_unsubscribe(monkeypatch):
    sent = {}

    def fake_send(to, subject, html, headers=None):
        sent.update(to=to, html=html, headers=headers)
        return True

    monkeypatch.setattr(emailer, "send", fake_send)
    monkeypatch.setattr(jobs, "build_digest", lambda user: ("Subject", "<p>hi</p>", []))
    user = db.get_or_create_user("owner@shop.co.uk")
    jobs.send_digest(user)
    assert "/unsubscribe/" in sent["headers"]["List-Unsubscribe"]
    assert sent["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"


def test_anonymous_reports_are_pruned():
    old = (datetime.now(timezone.utc) - timedelta(days=100)).isoformat(timespec="seconds")
    user = db.get_or_create_user("owner@shop.co.uk")
    with db.session() as conn:
        conn.execute("INSERT INTO reports (token, url, status, created_at) VALUES ('old', 'a.com', 'done', ?)", (old,))
        conn.execute("INSERT INTO reports (token, url, status, created_at) VALUES ('new', 'a.com', 'done', ?)", (db.now(),))
        conn.execute("INSERT INTO reports (token, url, user_id, status, created_at) VALUES ('mine', 'a.com', ?, 'done', ?)",
                     (user["id"], old))
    assert db.prune_anonymous_reports(90) == 1
    with db.session() as conn:
        left = {r[0] for r in conn.execute("SELECT token FROM reports")}
    assert left == {"new", "mine"}


def test_admin_shows_launch_checklist(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_EMAILS", {"owner@shop.co.uk"})
    sign_in(client)
    page = client.get("/admin").text
    assert "Launch checklist" in page and "Set COMPANY_ADDRESS" in page


def test_readiness_flags_test_mode_stripe(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    items = {i["name"]: i for i in legal.readiness()}
    assert items["Stripe connected"]["ok"] and not items["Stripe in live mode"]["ok"]
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_live_123")
    assert {i["name"]: i for i in legal.readiness()}["Stripe in live mode"]["ok"]
