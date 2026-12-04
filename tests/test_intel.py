"""Competitor intelligence engine: niche, discovery, AI visibility, pricing, tracking, grounded advice, digest."""

import json

import pytest

from app import ai, config, db, jobs
from app.intel import advice, dataforseo, digest, discovery, evidence, niche, pricing, report, store, tracking, visibility
from tests.conftest import FakeShop, product_html


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.setenv("DATAFORSEO_MODE", "demo")
    yield


# ---------- niche ----------

def test_niche_from_own_pages():
    site = {
        "title": "Acme Candles – Hand-poured soy candles",
        "meta_description": "Hand-poured soy wax candles and reed diffusers made in Devon",
        "sample_products": [{"name": "Lavender Soy Candle"}, {"name": "Fig Soy Candle"}, {"name": "Oud Reed Diffuser"}],
    }
    n = niche.detect(site, "acmecandles.co.uk")
    assert n["label"] == "soy candles"
    assert n["category"] == "Home fragrance"
    assert "acme" in n["brand_words"] and "acme" not in " ".join(n["keywords"])
    assert n["seed_searches"][0] == "soy candles"
    assert "soy candles" in n["ai_prompts"][0]


# ---------- discovery ----------

def test_excluded_sites():
    assert discovery.excluded("amazon.co.uk", "me.co.uk")
    assert discovery.excluded("candlereviews.co.uk", "me.co.uk") == "publisher or review site"
    assert discovery.excluded("shop.me.co.uk", "me.co.uk") == "your own site"
    assert discovery.excluded("wickandwillow.co.uk", "me.co.uk") is None


def test_finalize_pushes_down_sites_that_sell_other_things():
    mine = {"terms": ["candle", "soy", "wax"]}
    cands = [
        {"domain": "similar.co.uk", "found_by": ["search"], "prescore": 0.4, "shared_keywords": 50, "serp_hits": [],
         "site": {"product_count": 40}, "niche": {"terms": ["candle", "soy", "melt"]}},
        {"domain": "unrelated.co.uk", "found_by": ["search"], "prescore": 0.5, "shared_keywords": 60, "serp_hits": [],
         "site": {"product_count": 0}, "niche": {"terms": ["insurance", "quote"]}},
    ]
    out = discovery.finalize(cands, mine, 3)
    assert [c["domain"] for c in out] == ["similar.co.uk"]  # the unrelated site scores too low to keep
    assert cands[1]["relevance"] < 20 < out[0]["relevance"]
    assert "sells similar things" in out[0]["why_competitor"]


# ---------- AI visibility ----------

def test_brand_mentions_match_how_people_write_names():
    assert visibility._mentions("Try Ember & Oak for wooden wicks", "emberandoak.co.uk", "emberandoak")
    assert visibility._mentions("Acme Candles is lovely", "acmecandles.co.uk", "Acme Candles")
    assert not visibility._mentions("I like candles", "candles.co.uk", "candles")


# ---------- the whole report, on recorded sample data ----------

def test_full_report_on_sample_data(demo):
    you = FakeShop(title="Acme Candles – Hand-poured soy candles")
    you.set_product("lavender", "Lavender Soy Candle", "20.00")
    you.set_product("fig", "Fig Soy Candle", "22.00")
    you.set_product("snuffer", "Soy Wax Melts Pack", "21.00")
    rival = FakeShop(title="Rival Candles – soy candles")
    rival.set_product("lav", "Lavender Soy Candle 200g", "16.00")
    rival.set_product("matches", "Soy Candle Wick Trimmer", "17.00")
    rival.set_product("tray", "Soy Tealight Gift Tin", "15.00")  # 3+ prices needed for a typical price
    try:
        steps = []
        r = report.run(you.url, [rival.url], progress=steps.append)
    finally:
        you.close()
        rival.close()

    assert r["data_mode"] == "demo" and any("Sample data" in n for n in r["notes"])
    assert steps[0] == "Reading your site" and steps[-1] == "Writing your advice"
    assert r["niche"]["label"] == "soy candles"
    domains = [c["domain"] for c in r["competitors"]]
    assert domains[0].startswith("127.0.0.1")  # the one you typed in comes first
    assert "wickandwillow.example" in domains
    assert not {"amazon.co.uk", "which.co.uk"} & set(domains)
    assert any(e["domain"] == "amazon.co.uk" for e in r["excluded_sites"])
    wick = next(c for c in r["competitors"] if c["domain"] == "wickandwillow.example")
    assert {"search", "serp"} <= set(wick["found_by"]) and wick["why_competitor"]
    assert wick["ai_visibility"]["mentions"] > 0 and wick["backlinks"]["referring_domains"] == 186

    # Keyword gaps ranked by opportunity, with your rank attached.
    opp = [g["opportunity"] for g in r["keyword_gaps"]]
    assert opp == sorted(opp, reverse=True) and r["keyword_gaps"][0]["keyword"] == "wax melts"

    # AI visibility: you vs them, per engine.
    vis = r["ai_visibility"]
    assert set(vis["engines"]) == {"google_ai_overview", "chatgpt", "gemini"}
    mine = next(s for s in vis["share"] if s["is_you"])
    assert mine["mentions"] == 0 and vis["share"][0]["domain"] == "wickandwillow.example"
    assert any(o["domain"] == "thecandlereview.example" for o in vis["often_cited_elsewhere"])

    # Prices: like-for-like match and position.
    m = next(m for m in r["price_matches"] if m["your_product"] == "Lavender Soy Candle")
    assert (m["your_price"], m["their_price"], m["diff_pct"]) == (20.0, 16.0, -20)
    assert r["competitors"][0]["price_position"]["label"] == "cheaper"

    # Every piece of advice cites real evidence, and the rules' own claims pass the same check the AI's do.
    ev = evidence.Evidence()
    ev.items = r["evidence"]
    known = {c["domain"] for c in r["competitors"]} | {r["domain"]} | {e["domain"] for e in ev.items if e.get("domain")}
    adv = r["advice"]
    assert adv["improvements"] and adv["win_their_customers"]
    for i in adv["improvements"]:
        assert i["evidence"] and set(i["evidence"]) <= ev.ids(), i
    for w in adv["win_their_customers"]:
        assert set(w["evidence"]) <= ev.ids()
        for s in w["strengths"] + w["weaknesses"]:
            assert evidence.check_claim(s, w["evidence"], ev, known) is None, s
    assert any("ChatGPT" in i["title"] for i in adv["improvements"])
    json.dumps(r)  # the report is stored as JSON


def test_search_off_still_gives_a_report(shop):
    shop.set_product("lavender", "Lavender Candle", "20.00")
    r = report.run(shop.url, [])
    assert r["data_mode"] == "off" and r["competitors"] == []
    assert r["advice"]["improvements"]


# ---------- AI advice is checked against the evidence ----------

def test_ai_advice_that_isnt_backed_by_evidence_is_dropped(monkeypatch):
    rep = {
        "domain": "me.co.uk", "search_data": True,
        "you": {"domain": "me.co.uk", "traffic": 2300, "keywords": 1150, "top10": 125, "site": {"title": "Me – candles", "meta_description": "x"}},
        "competitors": [{"domain": "rival.co.uk", "traffic": 5400, "keywords": 2100, "top10": 591}],
        "keyword_gaps": [{"keyword": "wax melts", "volume": 12100, "your_rank": None, "competitors": [{"domain": "rival.co.uk", "rank": 3}]}],
    }
    ev = evidence.build(rep)
    gap_id = ev.find(topic="gap", keyword="wax melts")[0]
    rival_id = ev.find(domain="rival.co.uk", topic="search")[0]
    fake = {
        "site_summary": "A candle shop.", "headline": "Rival gets about 5,400 visits a month.", "headline_evidence": [rival_id],
        "improvements": [
            {"title": "Target wax melts", "why": "rival.co.uk ranks #3 for wax melts (12,100 searches/month).", "how": "Make a page.", "impact": "high", "effort": "medium", "evidence": [gap_id]},
            {"title": "Invented number", "why": "You could gain 40,000 visits.", "how": "x", "impact": "high", "effort": "quick", "evidence": [gap_id]},
            {"title": "No evidence", "why": "Trust me.", "how": "x", "impact": "low", "effort": "quick", "evidence": []},
            {"title": "Outside site", "why": "Copy bigcandles.co.uk.", "how": "x", "impact": "low", "effort": "quick", "evidence": [gap_id]},
        ],
        "win_their_customers": [
            {"competitor": "rival.co.uk", "tactic": "Win \"wax melts\" from them.", "strengths": ["About 5,400 visits a month.", "Ships 3,000 orders a day."], "weaknesses": [], "evidence": [gap_id, rival_id]},
            {"competitor": "ghost.co.uk", "tactic": "Beat them.", "strengths": [], "weaknesses": [], "evidence": [gap_id]},
        ],
    }
    monkeypatch.setattr(ai, "enabled", lambda: True)
    monkeypatch.setattr(ai, "_ask", lambda *a, **k: fake)
    out = advice.generate(rep, ev)
    titles = [i["title"] for i in out["improvements"]]
    assert titles[0] == "Target wax melts"
    assert not {"Invented number", "No evidence", "Outside site"} & set(titles)
    assert len(out["improvements"]) >= 2  # topped up from the rules
    win = out["win_their_customers"][0]
    assert win["competitor"] == "rival.co.uk" and win["strengths"] == ["About 5,400 visits a month."]
    assert all(w["competitor"] != "ghost.co.uk" for w in out["win_their_customers"])
    problems = " ".join(d["problem"] for d in out["grounding"]["dropped"])
    assert "40000" in problems and "bigcandles.co.uk" in problems and "ghost.co.uk" in problems
    assert out["headline"] == "Rival gets about 5,400 visits a month."


# ---------- tracking: sales, promotions, price history ----------

def _sale_html(name, price, was):
    return product_html(name, price).replace("<body>", f"<body><s class='price--compare'>£{was}</s>")


def test_sale_and_promo_changes_and_price_history(shop):
    shop.set_product("lavender", "Lavender Candle", "20.00")
    user = db.get_or_create_user("owner@shop.co.uk")
    cid = db.add_competitor(user["id"], shop.url, "Acme Candles")
    jobs.check_competitor(cid)

    shop.products["lavender"] = _sale_html("Lavender Candle", "15.00", "20.00")
    original = shop.render
    shop.render = lambda path: (
        ("<html><head><title>Acme</title></head><body><div class='announcement-bar'>20% off everything with code WINTER</div><h1>Welcome</h1></body></html>", "text/html")
        if path == "/" else original(path)
    )
    jobs.check_competitor(cid)
    kinds = {c["kind"] for c in db.pending_changes(user["id"])}
    assert {"price_drop", "sale_started", "promo_started"} <= kinds

    shop.render = lambda path: (
        ("<html><head><title>Acme</title></head><body><div class='announcement-bar'>Free UK delivery this weekend</div><h1>Welcome</h1></body></html>", "text/html")
        if path == "/" else original(path)
    )
    jobs.check_competitor(cid)
    rows = db.pending_changes(user["id"])
    promo = [r["summary"] for r in rows if r["kind"] == "promo_started"]
    assert any("20% off everything" in p for p in promo) and any("Free UK delivery" in p for p in promo)
    sale = next(r for r in rows if r["kind"] == "sale_started")
    assert "was £20, 25% off" in sale["summary"]
    assert tracking.importance(sale) == 3

    hist = store.price_history(cid)
    assert [h["price"] for h in hist] == [20.0, 15.0, 15.0]


def test_keyword_moves_flag_searches_you_compete_on():
    old = {"soy candles": {"rank": 14, "volume": 900}, "gift candles": {"rank": 2, "volume": 400}}
    new = {"soy candles": {"rank": 6, "volume": 900}, "candle making kit": {"rank": 4, "volume": 300}}
    ch = tracking.keyword_changes(old, new, yours={"soy candles": {"rank": 5}})
    up = next(c for c in ch if c["kind"] == "keyword_up")
    assert "you're #5" in up["summary"] and tracking.importance(up) == 3
    assert sorted(c["kind"] for c in ch) == ["keyword_lost", "keyword_new_top10", "keyword_up"]


# ---------- digest ----------

def test_digest_links_price_moves_to_your_products(shop):
    user = db.get_or_create_user("owner@shop.co.uk")
    db.create_report("tok", "https://me.co.uk", user["id"])
    db.update_report("tok", status="done", data={"you": {"domain": "me.co.uk", "site": {"sample_products": [
        {"name": "Lavender Soy Candle", "price": 18.0, "currency": "GBP"}]}}, "niche": {"brand_words": []}})
    shop.set_product("lavender", "Lavender Soy Candle", "20.00")
    cid = db.add_competitor(user["id"], shop.url, "Acme Candles")
    jobs.check_competitor(cid)
    shop.set_product("lavender", "Lavender Soy Candle", "14.00")
    jobs.check_competitor(cid)

    content = digest.build(db.get_user(user["id"]), db.list_competitors(user["id"]), db.pending_changes(user["id"]))
    top = content["highlights"][0]
    assert top["kind"] == "price_drop" and "similar to your \"Lavender Soy Candle\" at £18" in top["context"]
    assert content["actions"] and content["actions"][0]["changes"] == [top["ref"]]
    subject, html, ids = jobs.build_digest(db.get_user(user["id"]))
    assert "Your moves this week" in html and "similar to your" in html


def test_ai_digest_text_is_checked(shop, monkeypatch):
    user = db.get_or_create_user("owner@shop.co.uk")
    shop.set_product("lavender", "Lavender Candle", "20.00")
    cid = db.add_competitor(user["id"], shop.url, "Acme Candles")
    jobs.check_competitor(cid)
    shop.set_product("lavender", "Lavender Candle", "25.00")
    jobs.check_competitor(cid)
    monkeypatch.setattr(ai, "enabled", lambda: True)
    monkeypatch.setattr(ai, "_ask", lambda *a, **k: {
        "intro": "Acme Candles raised the Lavender Candle from £20 to £25.", "intro_changes": ["C1"],
        "competitors": [{"name": "Acme Candles", "what_it_means": "They probably sell 900 a week.", "what_to_do": "Hold your price.", "changes": ["C1"]}],
        "actions": [{"title": "Hold your price", "detail": "Their Lavender Candle is now £25.", "changes": ["C1"]},
                    {"title": "Made up", "detail": "Cut prices by 30%.", "changes": ["C1"]}],
    })
    content = digest.build(db.get_user(user["id"]), db.list_competitors(user["id"]), db.pending_changes(user["id"]))
    assert content["method"] == "ai"
    assert content["intro"].startswith("Acme Candles raised")
    assert "900" not in content["notes"]["Acme Candles"]["what_it_means"]  # unbacked number replaced
    assert [a["title"] for a in content["actions"]] == ["Hold your price"]


# ---------- DataForSEO client ----------

def _ok(result, cost=0.01):
    return {"status_code": 20000, "tasks": [{"status_code": 20000, "cost": cost, "result": [result]}]}


def test_client_caches_logs_cost_and_respects_budget(monkeypatch):
    monkeypatch.setattr(config, "DATAFORSEO_LOGIN", "x")
    monkeypatch.setattr(config, "DATAFORSEO_PASSWORD", "y")
    monkeypatch.setenv("DATAFORSEO_DAILY_BUDGET_USD", "0.015")
    calls = []

    def fake_http(path, task):
        calls.append(path)
        return _ok({"target": task["target"], "rank": 100, "backlinks": 50, "referring_domains": 9})

    monkeypatch.setattr(dataforseo, "_http", fake_http)
    assert dataforseo.mode() == "live"
    assert dataforseo.backlinks("a.co.uk")["referring_domains"] == 9
    assert dataforseo.backlinks("a.co.uk")["referring_domains"] == 9  # cached
    assert len(calls) == 1 and store.spend_since(24) == pytest.approx(0.01)
    dataforseo.backlinks("b.co.uk")  # 0.02 spent now
    with pytest.raises(dataforseo.BudgetExceeded):
        dataforseo.backlinks("c.co.uk")


def test_client_errors_and_empty_results(monkeypatch):
    monkeypatch.setattr(config, "DATAFORSEO_LOGIN", "x")
    monkeypatch.setattr(config, "DATAFORSEO_PASSWORD", "y")
    monkeypatch.setattr(dataforseo, "_http", lambda p, t: {"status_code": 20000, "tasks": [{"status_code": 40102, "status_message": "No Search Results.", "result": None}]})
    assert dataforseo.competitors("tiny.co.uk") == []
    monkeypatch.setattr(dataforseo, "_http", lambda p, t: {"status_code": 20000, "tasks": [{"status_code": 40501, "status_message": "Invalid Field"}]})
    with pytest.raises(dataforseo.DataForSEOError):
        dataforseo.overview("bad.co.uk")


def test_off_without_login():
    assert dataforseo.mode() == "off" and not dataforseo.enabled()


def test_product_matching_is_cautious():
    yours = [{"name": "Lavender Soy Candle", "price": 20.0, "currency": "GBP"}, {"name": "Gift Box", "price": 30.0, "currency": "GBP"}]
    theirs = [{"name": "Lavender & Honey Soy Candle 200g", "price": 16.0, "currency": "GBP"}, {"name": "Oak Wick Trimmer", "price": 9.0, "currency": "GBP"}]
    m = pricing.match_products(yours, theirs)
    assert len(m) == 1 and m[0]["their_product"].startswith("Lavender") and m[0]["diff_pct"] == -20
    assert pricing.position(20, 16)["label"] == "cheaper" and pricing.position(20, 21)["label"] == "similar"
