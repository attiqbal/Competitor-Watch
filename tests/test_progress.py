"""Before-and-after tracking (app/progress.py): baseline, fixes, weekly re-checks, live rank checks."""

import pytest
from fastapi.testclient import TestClient

from app import config, db, jobs, plans, progress, tasks
from app.intel import dataforseo, store
from tests.conftest import sign_in


def _report(domain="me.co.uk", seo=62, aeo=40, failing=("IDX-03",)):
    return {
        "domain": domain, "url": f"https://{domain}", "search_data": True, "data_mode": "live",
        "niche": {"brand_words": ["acme"]},
        "keyword_gaps": [{"keyword": "oud candles", "volume": 900, "opportunity": 800, "competitors": []}],
        "you": {
            "domain": domain, "url": f"https://{domain}", "seo_score": seo, "aeo_score": aeo, "traffic": 1200, "keywords": 80,
            "ranks": {"soy candles": {"rank": 23, "volume": 2400}, "acme candles": {"rank": 1, "volume": 300},
                      "candle gift set": {"rank": 8, "volume": 1000}},
            "seo_audit": {"findings": [{"rule": r, "severity": "critical"} for r in failing] + [{"rule": "IMG-01", "severity": "tip"}]},
            "site": {"title": "Acme"},
        },
        "competitors": [],
        "advice": {"improvements": [
            {"title": 'Write a page that targets "soy candles"', "why": "You're 23rd.", "how": "Add a guide.", "impact": "high", "effort": "medium", "evidence": []},
        ]},
    }


def _user(store_url="https://me.co.uk", plan="starter"):
    user = db.get_or_create_user("owner@shop.co.uk")
    db.update_store(user["id"], store_url, "Acme")
    with db.session() as conn:
        conn.execute("UPDATE users SET plan = ? WHERE id = ?", (plan, user["id"]))
    return db.get_user(user["id"])


def _set_time(table, when, where="1=1"):
    col = {"site_snapshots": "taken_at", "applied_fixes": "applied_at", "rank_checks": "checked_at"}[table]
    with db.session() as conn:
        conn.execute(f"UPDATE {table} SET {col} = ? WHERE {where}", (when,))
        if table == "rank_checks":
            conn.execute(f"UPDATE rank_checks SET posted_at = ? WHERE {where}", (when,))


def test_baseline_from_own_report_picks_searches_without_brand_names():
    user = _user()
    assert progress.record_report(user["id"], "t1", _report())
    assert not progress.record_report(user["id"], "t1", _report())  # once per report
    kws = {k["keyword"]: k["source"] for k in progress.tracked(user["id"])}
    assert kws == {"soy candles": "ranking", "candle gift set": "ranking", "oud candles": "gap"}
    s = progress.summary(user["id"])
    rows = {k["keyword"]: k for k in s["keywords"]}
    assert rows["soy candles"]["first_text"] == "23rd" and rows["soy candles"]["first"]["source"] == "labs"
    assert rows["oud candles"]["first_text"] == "not in the top 30"
    assert s["seo_now"] == 62 and s["top10"]["after"] == 1


def test_report_on_someone_elses_site_is_not_a_baseline():
    user = _user()
    assert not progress.record_report(user["id"], "t1", _report(domain="rival.co.uk"))
    assert progress.tracked(user["id"]) == []


def test_keyword_cap_follows_the_plan():
    user = _user(plan="free")
    assert plans.for_user(user).rank_keywords == 5
    for i in range(5):
        assert progress.add_keyword(user["id"], f"search {i}") is None
    assert "up to 5" in progress.add_keyword(user["id"], "one more")
    assert "already" in progress.add_keyword(user["id"], "Search 1 ")


def test_find_rank_reads_the_result_url_not_the_domain_field():
    items = [
        {"type": "organic", "rank_group": 1, "domain": "www.google.com", "url": "https://rival.co.uk/a"},
        {"type": "organic", "rank_group": 9, "domain": "www.google.com", "url": "https://shop.me.co.uk/soy"},
    ]
    assert dataforseo.find_rank(items, "me.co.uk") == (9, "https://shop.me.co.uk/soy")
    assert dataforseo.find_rank(items, "notme.co.uk") == (None, None)
    assert dataforseo.rank_check_cost(10, 30) == pytest.approx(0.018)


def test_fix_then_weekly_recheck_shows_before_and_after(monkeypatch):
    user = _user()
    progress.record_report(user["id"], "t1", _report())
    _set_time("site_snapshots", "2026-11-01T09:00:00+00:00")
    _set_time("rank_checks", "2026-11-01T09:00:00+00:00")
    fix = {"title": 'Write a page that targets "soy candles"', "why": "", "how": "", "rule": None}
    seo_fix = {"title": "Add a meta description", "why": "", "how": "", "rule": "IDX-03"}
    progress.mark_fix(user["id"], "t1", "0", fix, True)
    progress.mark_fix(user["id"], "t1", "1", seo_fix, True)
    _set_time("applied_fixes", "2026-11-03T09:00:00+00:00")
    s = progress.summary(user["id"])
    assert all(o["waiting"] for o in s["outcomes"])
    assert "after the next weekly re-check" in s["outcomes"][0]["sentence"]

    # Weekly re-check: audit improved and IDX-03 passes; Google check (demo-style instant answer) finds you 9th.
    from app.seo import audit as seo_audit
    monkeypatch.setattr(seo_audit, "audit_site", lambda url, **kw: {
        "score": 78, "pages": [{"status": 200}], "findings": [], "aeo": {"score": 55, "findings": []}})
    monkeypatch.setenv("DATAFORSEO_MODE", "demo")
    ranks = {"soy candles": 9, "candle gift set": 7, "oud candles": None}

    def fake_post(keywords, depth=30):
        return [{"keyword": k, "task_id": "x", "items": [{"type": "organic", "rank_group": ranks[k], "url": "https://me.co.uk/p"}] if ranks[k] else []} for k in keywords]

    monkeypatch.setattr(dataforseo, "post_rank_checks", fake_post)
    monkeypatch.setattr(dataforseo, "traffic_estimates", lambda d: {"me.co.uk": {"traffic": 1500, "keywords": 90}})
    assert progress.recheck_site(user["id"])

    s = progress.summary(user["id"])
    by_title = {o["fix"]["title"]: o for o in s["outcomes"]}
    o = by_title['Write a page that targets "soy candles"']
    assert o["linked"] and o["moves"][0]["text"] == "from 23rd to 9th"
    assert o["sentence"].startswith('Since you fixed “Write a page that targets "soy candles"” on 3 Nov, you moved from 23rd to 9th for "soy candles"')
    assert "SEO health 62 → 78" in o["sentence"]
    v = by_title["Add a meta description"]
    assert v["verified"] is True and "confirms the problem is gone" in v["sentence"]
    assert s["seo"] == {"before": 62, "after": 78, "change": 16}
    assert s["top10"] == {"before": 1, "after": 2}
    assert any(e["kind"] == "up" and "soy candles" in e["text"] for e in s["events"])

    section = progress.digest_section(user["id"])
    assert section["lines"] and "Since your baseline on 1 Nov" in section["since"]
    assert "not proof" in section["caveat"]


def test_still_failing_rule_is_reported_honestly(monkeypatch):
    user = _user()
    progress.record_report(user["id"], "t1", _report())
    _set_time("site_snapshots", "2026-11-01T09:00:00+00:00")
    progress.mark_fix(user["id"], "t1", "1", {"title": "Add a meta description", "rule": "IDX-03"}, True)
    _set_time("applied_fixes", "2026-11-03T09:00:00+00:00")
    with db.session() as conn:
        conn.execute("INSERT INTO site_snapshots (user_id, domain, taken_at, source, seo_score, aeo_score, failing) "
                     "VALUES (?, 'me.co.uk', '2026-11-08T09:00:00+00:00', 'weekly', 62, 40, '[\"IDX-03\"]')", (user["id"],))
    o = progress.summary(user["id"])["outcomes"][0]
    assert o["verified"] is False and "still finds this problem" in o["sentence"]
    assert "no change in your scores" in o["sentence"]


def test_live_rank_checks_post_then_collect(monkeypatch):
    monkeypatch.setattr(config, "DATAFORSEO_LOGIN", "x")
    monkeypatch.setattr(config, "DATAFORSEO_PASSWORD", "y")
    user = _user()
    progress.add_keyword(user["id"], "soy candles")
    progress.add_keyword(user["id"], "oud candles")
    sent = {}

    class Resp:
        def __init__(self, body, code=200):
            self.body, self.status_code = body, code

        def json(self):
            return self.body

        def raise_for_status(self):
            pass

    def fake_post(url, json, auth, timeout):
        sent["url"], sent["payload"] = url, json
        return Resp({"tasks": [{"id": f"id-{t['tag']}", "status_code": 20100, "cost": 0.0018, "data": {"tag": t["tag"]}} for t in json]})

    ready = {"id-soy candles": [{"type": "organic", "rank_group": 12, "url": "https://me.co.uk/x"}]}

    def fake_get(url, auth, timeout):
        tid = url.rsplit("/", 1)[1]
        if tid in ready:
            return Resp({"tasks": [{"status_code": 20000, "result": [{"items": ready[tid]}]}]})
        return Resp({"tasks": [{"status_code": 40602, "status_message": "Task In Queue."}]})

    monkeypatch.setattr(dataforseo.httpx, "post", fake_post)
    monkeypatch.setattr(dataforseo.httpx, "get", fake_get)
    assert progress.run_rank_check(user["id"]) == 2
    assert sent["url"].endswith("/serp/google/organic/task_post")
    assert {p["depth"] for p in sent["payload"]} == {30} and sent["payload"][0]["location_code"] == 2826
    assert store.spend_since(24) == pytest.approx(0.0036)
    assert progress.run_rank_check(user["id"]) == 0  # already waiting: no double spend

    with pytest.raises(RuntimeError):
        progress.collect_ranks(user["id"])  # one still queued -> the job retries later
    ready["id-oud candles"] = []
    assert progress.collect_ranks(user["id"]) == 1
    rows = {k["keyword"]: k for k in progress.summary(user["id"])["keywords"]}
    assert rows["soy candles"]["last_text"] == "12th" and rows["oud candles"]["last_text"] == "not in the top 30"


def test_rank_checks_respect_the_daily_budget(monkeypatch):
    monkeypatch.setattr(config, "DATAFORSEO_LOGIN", "x")
    monkeypatch.setattr(config, "DATAFORSEO_PASSWORD", "y")
    monkeypatch.setenv("DATAFORSEO_DAILY_BUDGET_USD", "0.001")
    with pytest.raises(dataforseo.BudgetExceeded):
        dataforseo.post_rank_checks(["a", "b"])


def test_ticking_a_fix_on_your_report_and_the_dashboard_card(monkeypatch):
    with TestClient(__import__("app.main", fromlist=["app"]).app) as client:
        sign_in(client)
        user = db.get_or_create_user("owner@shop.co.uk")
        db.update_store(user["id"], "https://me.co.uk", "Acme")
        db.create_report("tok", "https://me.co.uk", user["id"])
        db.update_report("tok", status="done", data=_report())
        progress.record_report(user["id"], "tok", _report())

        page = client.get("/r/tok").text
        assert 'data-sync="/r/tok/fixes/"' in page
        r = client.post("/r/tok/fixes/0", data={"done": "1"})
        assert r.status_code == 200 and r.json()["done"]
        assert progress.applied_keys(user["id"], "tok") == {"0"}
        assert 'data-done="1"' in client.get("/r/tok").text
        assert client.post("/r/tok/fixes/99", data={"done": "1"}).status_code == 404

        dash = client.get("/dashboard").text
        assert "Your results" in dash and "soy candles" in dash and "we&#39;ll show the effect" in dash.lower()
        r = client.post("/results/keywords", data={"keyword": "Beeswax Candles"}, follow_redirects=True)
        assert "beeswax candles" in r.text

        client.post("/r/tok/fixes/0", data={"done": "0"})
        assert progress.applied_keys(user["id"], "tok") == set()

    other = TestClient(__import__("app.main", fromlist=["app"]).app)
    assert other.post("/r/tok/fixes/0", data={"done": "1"}).status_code == 404  # not signed in


def test_digest_shows_results_section(shop):
    user = _user()
    progress.record_report(user["id"], "t1", _report())
    _set_time("site_snapshots", "2026-11-01T09:00:00+00:00")
    with db.session() as conn:
        conn.execute("INSERT INTO site_snapshots (user_id, domain, taken_at, source, seo_score, aeo_score, failing) "
                     "VALUES (?, 'me.co.uk', '2026-11-08T09:00:00+00:00', 'weekly', 70, 40, '[]')", (user["id"],))
    db.add_competitor(user["id"], shop.url, "Rival")
    subject, html, _ = jobs.build_digest(db.get_user(user["id"]))
    assert "Your results" in html and "SEO health 62 → 70" in html


def test_weekly_refresh_queues_site_rechecks():
    _user(plan="starter")
    db.get_or_create_user("nostore@x.co.uk")
    jobs.weekly_refresh()
    kinds = [j["kind"] for j in tasks.recent(50)]
    assert kinds.count("site_recheck") == 1
