"""Production plumbing: migrations, job queue, plans, billing, auth, security, account."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from app import account, backup, billing, config, db, jobs, migrate, plans, security, tasks
from app.main import app
from tests.conftest import sign_in

SECRET = "whsec_test"


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _user(email="owner@shop.co.uk", **fields):
    user = db.get_or_create_user(email)
    if fields:
        cols = ", ".join(f"{k} = ?" for k in fields)
        with db.session() as conn:
            conn.execute(f"UPDATE users SET {cols} WHERE id = ?", (*fields.values(), user["id"]))
    return db.get_user(user["id"])


# ---------- migrations ----------

def test_migrations_are_applied_once():
    conn = db.connect()
    conn.isolation_level = None
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(migrate.MIGRATIONS)
    assert migrate.run(conn) == len(migrate.MIGRATIONS)  # running again changes nothing
    cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
    assert {"plan", "stripe_customer_id", "session_version"} <= cols
    conn.close()


# ---------- job queue ----------

def test_jobs_run_retry_and_fail():
    calls = []

    @tasks.handler("t_ok")
    def ok(p):
        calls.append(p["n"])

    @tasks.handler("t_bad")
    def bad(p):
        raise ValueError("boom")

    tasks.enqueue("t_ok", {"n": 1})
    bad_id = tasks.enqueue("t_bad", {}, max_attempts=2)
    tasks.run_pending()
    assert calls == [1]
    with db.session() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (bad_id,)).fetchone()
        assert row["status"] == "queued" and row["attempts"] == 1 and "boom" in row["last_error"]
        conn.execute("UPDATE jobs SET run_at = ? WHERE id = ?", (db.now(), bad_id))  # skip the retry wait
    tasks.run_pending()
    assert tasks.stats() == {"done": 1, "failed": 1}


def test_jobs_dedupe_and_priority():
    order = []

    @tasks.handler("t_order")
    def rec(p):
        order.append(p["name"])

    assert tasks.enqueue("t_order", {"name": "nightly"}, dedupe_key="k") is not None
    assert tasks.enqueue("t_order", {"name": "dupe"}, dedupe_key="k") is None
    tasks.enqueue("t_order", {"name": "someone waiting"}, priority=tasks.INTERACTIVE)
    tasks.run_pending()
    assert order == ["someone waiting", "nightly"]
    assert tasks.enqueue("t_order", {"name": "again"}, dedupe_key="k") is not None  # done jobs free the key


def test_stale_running_jobs_are_requeued():
    jid = tasks.enqueue("t_x", {})
    with db.session() as conn:
        conn.execute("UPDATE jobs SET status = 'running', started_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (jid,))
    assert tasks.requeue_stale() == 1


# ---------- plans ----------

def test_plan_for_user_follows_subscription_status(monkeypatch):
    assert plans.for_user(None).key == "free"
    assert plans.for_user(_user(plan="growth", subscription_status="trialing")).key == "growth"
    assert plans.for_user(_user(plan="growth", subscription_status="canceled")).key == "free"
    monkeypatch.setattr(plans, "COMPED_EMAILS", {"owner@shop.co.uk": "agency"})
    assert plans.for_user(_user()).key == "agency"


def test_free_digest_is_monthly():
    from datetime import datetime

    free = _user()
    paid = _user("p@x.co.uk", plan="starter", subscription_status="active")
    assert jobs.digest_due(free, datetime(2026, 12, 7)) and not jobs.digest_due(free, datetime(2026, 12, 14))
    assert jobs.digest_due(paid, datetime(2026, 12, 14))


def test_daily_checks_only_for_paid_plans():
    free = _user()
    paid = _user("p@x.co.uk", plan="starter", subscription_status="active")
    db.add_competitor(free["id"], "https://a.example", "a")
    db.add_competitor(paid["id"], "https://b.example", "b")
    assert jobs.check_all(daily=True) == 1
    assert jobs.check_all(daily=True) == 0  # already queued


# ---------- billing ----------

def _event(kind, obj, eid="evt_1"):
    return {"id": eid, "type": kind, "data": {"object": obj}}


def _sub(customer, price, status="active", sid="sub_1", **extra):
    return {"id": sid, "customer": customer, "status": status,
            "items": {"data": [{"price": {"id": price}, "current_period_end": 1800000000}]}, **extra}


def test_webhook_signature_and_plan_sync(client, monkeypatch):
    monkeypatch.setattr(billing, "STRIPE_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("STRIPE_PRICE_GROWTH_MONTHLY", "price_growth")
    user = _user(stripe_customer_id="cus_1")
    body = json.dumps(_event("customer.subscription.created",
                             _sub("cus_1", "price_growth", "trialing", trial_start=1))).encode()

    bad = client.post("/billing/webhook", content=body, headers={"stripe-signature": "t=1,v1=nope"})
    assert bad.status_code == 400
    ok = client.post("/billing/webhook", content=body, headers={"stripe-signature": billing.sign(body, SECRET)})
    assert ok.json()["result"] == "ok"
    u = db.get_user(user["id"])
    assert (u["plan"], u["subscription_status"], u["trial_used"]) == ("growth", "trialing", 1)
    assert u["current_period_end"].startswith("2027")
    again = client.post("/billing/webhook", content=body, headers={"stripe-signature": billing.sign(body, SECRET)})
    assert again.json()["result"] == "duplicate"

    billing.handle_event(_event("customer.subscription.deleted", _sub("cus_1", "price_growth", "canceled"), "evt_2"))
    assert plans.for_user(db.get_user(user["id"])).key == "free"


def test_old_signature_is_rejected():
    body = b"{}"
    assert not billing.verify_signature(body, billing.sign(body, SECRET, timestamp=int(time.time()) - 3600), SECRET)


def test_checkout_sends_growth_trial_to_stripe(client, monkeypatch):
    sent = []

    def fake_stripe(method, path, data=None, idempotency_key=None):
        sent.append((path, data))
        return {"id": "cus_new"} if path == "/customers" else {"url": "https://checkout.stripe.com/c/pay/x"}

    monkeypatch.setattr(billing, "STRIPE_SECRET_KEY", "sk_test")
    monkeypatch.setattr(billing, "stripe", fake_stripe)
    monkeypatch.setenv("STRIPE_PRICE_GROWTH_MONTHLY", "price_growth")
    sign_in(client)
    r = client.post("/billing/checkout", data={"plan": "growth", "interval": "month"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://checkout.stripe.com")
    session = dict(sent)["/checkout/sessions"]
    assert session["subscription_data"]["trial_period_days"] == 14
    assert session["payment_method_collection"] == "always"
    assert session["line_items"][0]["price"] == "price_growth"
    assert ("line_items[0][price]", "price_growth") in billing._flatten(session)


def test_pricing_page_without_stripe(client):
    page = client.get("/pricing").text
    for name in ("Free", "Starter", "Growth", "Agency", "£19", "£49", "£129"):
        assert name in page
    sign_in(client)
    r = client.post("/billing/checkout", data={"plan": "starter"})
    assert "switched on yet" in r.text


# ---------- auth ----------

def test_sign_in_link_works_once_and_honours_next(client):
    r, link = sign_in(client, next_path="/pricing")
    assert r.status_code == 303 and r.headers["location"] == "/pricing"
    assert "already used" in client.get(link).text


def test_sign_in_ignores_offsite_next(client):
    r, _ = sign_in(client, next_path="//evil.example/x")
    assert r.headers["location"] == "/dashboard"


def test_sign_out_everywhere_kills_other_sessions():
    with TestClient(app) as a, TestClient(app) as b:
        sign_in(a)
        sign_in(b)
        assert "Your dashboard" in b.get("/dashboard").text
        a.post("/account/sign-out-everywhere")
        r = b.get("/dashboard", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"


def test_login_is_rate_limited(client):
    for _ in range(security.LIMITS["login_email"][0]):
        assert client.post("/login", data={"email": "a@b.co.uk"}).status_code == 200
    assert client.post("/login", data={"email": "a@b.co.uk"}).status_code == 429


# ---------- security ----------

def test_security_headers_and_request_id(client):
    r = client.get("/")
    assert r.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert len(r.headers["x-request-id"]) >= 8


def test_cross_site_post_is_blocked(client, monkeypatch):
    r = client.post("/login", data={"email": "a@b.co.uk"}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/login", data={"email": "a@b.co.uk"}, headers={"origin": "http://testserver"})
    assert r.status_code == 200
    monkeypatch.setattr(billing, "STRIPE_WEBHOOK_SECRET", SECRET)
    r = client.post("/billing/webhook", content=b"{}", headers={"origin": "https://evil.example"})
    assert r.status_code == 400  # reached the webhook (bad signature), not blocked as cross-site


def test_unexpected_error_shows_friendly_page(client, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(account, "reports_this_month", broken)
    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.post("/analyse", data={"url": "https://shop.example"})
    assert r.status_code == 500 and "Something went wrong" in r.text and "kaboom" not in r.text


def test_health(client):
    assert client.get("/health").json()["ok"] is True


# ---------- plan limits ----------

def test_free_plan_competitor_limit(client):
    sign_in(client)
    client.post("/competitors", data={"url": "https://one.example"})
    r = client.post("/competitors", data={"url": "https://two.example"})
    assert "Competitor limit reached" in r.text
    assert len(db.list_competitors(db.get_or_create_user("owner@shop.co.uk")["id"])) == 1


def test_anonymous_monthly_report_limit(client, monkeypatch):
    monkeypatch.setattr(tasks, "enqueue", lambda *a, **k: 1)  # don't really run reports
    for _ in range(plans.PLANS["free"].reports_per_month):
        assert client.post("/analyse", data={"url": "https://shop.example"}, follow_redirects=False).status_code == 303
    r = client.post("/analyse", data={"url": "https://shop.example"})
    assert r.status_code == 429 and "Monthly report limit" in r.text


# ---------- account ----------

def test_export_and_delete_account(client):
    sign_in(client)
    uid = db.get_or_create_user("owner@shop.co.uk")["id"]
    cid = db.add_competitor(uid, "https://rival.example", "rival")
    db.add_changes(cid, [{"category": "price", "kind": "price_drop", "summary": "cheaper"}])
    jobs.send_digest(db.get_user(uid))
    data = client.get("/account/export").json()
    assert data["account"]["email"] == "owner@shop.co.uk" and len(data["changes"]) == 1

    assert "Not deleted" in client.post("/account/delete", data={"confirm": "wrong"}).text
    r = client.post("/account/delete", data={"confirm": "owner@shop.co.uk"}, follow_redirects=False)
    assert r.status_code == 303
    assert db.get_user(uid) is None and db.get_competitor(cid) is None


def test_admin_page_is_hidden(client, monkeypatch):
    sign_in(client)
    assert client.get("/admin").status_code == 404
    monkeypatch.setattr(config, "ADMIN_EMAILS", {"owner@shop.co.uk"})
    page = client.get("/admin").text
    assert "Background jobs" in page and "owner@shop.co.uk" in page


def test_backup_keeps_recent_copies(monkeypatch):
    monkeypatch.setattr(backup, "KEEP", 2)
    for _ in range(3):
        assert backup.run().exists()
        time.sleep(1.01)
    assert len(backup.latest()) == 2


def test_production_refuses_weak_secret(monkeypatch):
    monkeypatch.setattr(config, "IS_PRODUCTION", True)
    monkeypatch.setattr(config, "SECRET_KEY", "short")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        config.check_production_settings()


# ---------- SEO audit API protections ----------

def test_seo_api_blocks_private_addresses_and_needs_login_for_site(client):
    assert not security.is_public_host("127.0.0.1") and not security.is_public_host("localhost")
    assert not security.is_public_host("10.1.2.3") and not security.is_public_host("metadata.internal")
    r = client.post("/api/seo/audit", json={"url": "http://127.0.0.1:9/"})
    assert r.status_code == 400
    r = client.post("/api/seo/audit-site", json={"url": "https://example.com"})
    assert r.status_code == 401


def test_seo_html_audit_is_rate_limited(client, monkeypatch):
    monkeypatch.setitem(security.LIMITS, "seo_html_ip", (2, 3600))
    body = {"url": "https://shop.example/p", "html": "<html><head><title>x</title></head><body></body></html>"}
    assert client.post("/api/seo/audit", json=body).status_code == 200
    assert client.post("/api/seo/audit", json=body).status_code == 200
    assert client.post("/api/seo/audit", json=body).status_code == 429


# ---------- report uses the full SEO audit engine ----------

def test_report_attaches_full_seo_audit(shop):
    from app.intel import report as intel_report

    shop.set_product("lavender", "Lavender Candle", "20.00")
    me = {"domain": "acme", "url": shop.url}
    gone = {"domain": "gone.invalid", "url": "https://gone.invalid"}
    intel_report._seo_scores(me, [gone])
    assert me["seo_audit"]["source"] == "full" and me["seo_audit"]["rule_version"]
    assert isinstance(me["seo_score"], int) and me["seo_audit"]["findings"]
    assert "seo_audit" not in gone  # unreachable sites get no score rather than a misleading one

    from app import report_view

    audit = report_view.audit_for(me)
    assert audit["source"] == "full" and audit["score"] == me["seo_score"]
