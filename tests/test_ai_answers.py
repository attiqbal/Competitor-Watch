"""Buyer questions, AI-answer checks (ChatGPT, Gemini, Google AI Overviews), weekly share of voice and advice."""

import time

import pytest
from fastapi.testclient import TestClient

from app import db, jobs
from app.intel import ai_watch, dataforseo, questions, store, visibility
from tests.conftest import sign_in


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.setenv("DATAFORSEO_MODE", "demo")
    yield


# ---------- questions come from what the site really offers ----------

WAVES = {
    "title": "WAVES STUDIOS", "h1": "SHOP 40% OFF", "meta_description": "The uniform for modern living.",
    "sample_products": [{"name": n} for n in [
        "Zipped Cropped Hoodie - Cuffed Hem", "Cross-Front Teardrop Sports Bra", "Single Shoulder Sports Bra",
        "Halter V-neck Sports Bra", "Essential Sports Bra", "Essential Body Tank", "Crossover Seamless Scrunch Shorts"]],
}


def test_shop_questions_use_product_types_and_searches_not_the_brand():
    kws = [{"keyword": "vintage oversized t-shirts", "volume": 210}, {"keyword": "waves studios", "volume": 500},
           {"keyword": "how to wash a bra", "volume": 900}]
    qs = questions.generate(WAVES, "wavesstudios.com", {"label": "sport bra", "brand_words": ["waves", "studios"]},
                            search_keywords=kws, competitors=["Adanola"], brand_name="WAVES STUDIOS")
    texts = [q["text"] for q in qs]
    assert texts[0] == "What are the best sports bras to buy in the UK?"
    assert any("vintage oversized t-shirts" in t for t in texts)
    assert any(q["intent"] == "alternative" and "Adanola" in q["text"] for q in qs)
    assert not any("waves" in t.lower() or "wash" in t.lower() for t in texts)
    assert all(t.endswith("?") for t in texts) and len(qs) <= 6


def test_service_site_questions_come_from_the_headline():
    site = {"title": "Mock Test Room: IELTS, PTE, TOEFL, OET", "h1": "IELTS, PTE, TOEFL and OET practice tests", "sample_products": []}
    # The live niche reading counted the exam names as the site's brand; questions must not drop them.
    qs = questions.generate(site, "mocktestroom.com", {"label": "practice", "brand_words": ["ielts", "mock", "oet", "pte", "room", "test", "toefl"]},
                            brand_name="mocktestroom")
    texts = [q["text"] for q in qs]
    assert texts[0] == "What is the best website for IELTS practice tests?"
    assert any("PTE practice tests" in t for t in texts)
    assert not any("practice in the UK" in t or "shops" in t for t in texts)  # the old, wrong question shape


def test_single_product_shop_and_budget_question():
    site = {"title": "Team Supply", "h1": "Team Supply", "product_count": 380, "price_median": 21.5,
            "sample_products": [{"name": "Mitre Impel Evo Training Football, Size 4"}]}
    texts = [q["text"] for q in questions.generate(site, "teamsupply.uk", {"label": "training"})]
    assert texts[0] == "What are the best training footballs to buy in the UK?"
    assert "What are good training footballs under £25?" in texts


def test_user_questions_are_cleaned():
    out = questions.clean_user_questions("1. Best padel rackets?\n\n- best padel rackets?\n  Where to buy netball posts?  \nhi", 5)
    assert out == ["Best padel rackets?", "Where to buy netball posts?"]


# ---------- links and models ----------

def test_google_redirect_links_are_unwrapped_or_dropped():
    assert dataforseo.real_link("https://www.google.com/url?url=https://www.which.co.uk/x&sa=U") == "https://www.which.co.uk/x"
    assert dataforseo.real_link("https://vertexaisearch.cloud.google.com/grounding-api-redirect/AbF9") is None
    assert dataforseo.real_link("https://adanola.com/products/x") == "https://adanola.com/products/x"
    text, refs = dataforseo._overview_parts({"references": [
        {"domain": "www.google.com", "url": "https://www.google.com/search?q=sports+bras"},
        {"domain": "www.which.co.uk", "url": "https://www.which.co.uk/reviews", "source": "Which?"}]})
    assert [r["domain"] for r in dataforseo._dedupe(refs)] == ["which.co.uk"]


def test_model_is_picked_from_the_live_list_and_retried(monkeypatch):
    monkeypatch.setenv("DATAFORSEO_MODE", "live")
    monkeypatch.setattr(dataforseo.config, "DATAFORSEO_LOGIN", "x")
    monkeypatch.setattr(dataforseo.config, "DATAFORSEO_PASSWORD", "y")
    listed = [{"model_name": m, "web_search_supported": True} for m in
              ["gemini-2.0-flash", "gemini-3-flash", "gemini-3-flash-lite", "gemini-3.1-flash-preview", "gemini-3-pro"]]
    monkeypatch.setattr(dataforseo, "llm_models", lambda engine: listed)
    assert dataforseo.pick_model("gemini") == "gemini-3-flash"
    monkeypatch.setenv("DATAFORSEO_GEMINI_MODEL", "gemini-custom")
    assert dataforseo.pick_model("gemini") == "gemini-custom"

    calls = []

    def fake(engine, prompt, model):
        calls.append(model)
        if model == "gemini-custom":
            raise dataforseo.DataForSEOError("DataForSEO: Invalid Field: 'model_name'. (40501)")
        return {"text": "ok", "references": [], "model": model, "fan_out": []}

    monkeypatch.setattr(dataforseo, "_llm_answer", fake)
    monkeypatch.setattr(store, "cache_delete", lambda key: None)
    assert dataforseo.llm_answer("gemini", "q?")["model"] == "gemini-3-flash"
    assert calls == ["gemini-custom", "gemini-3-flash"]


# ---------- answers: brands, citations, advice ----------

def test_brands_named_in_an_answer():
    text = ("Here are some options:\n\n1. **Adanola** – soft, matte fabrics.\n2. **Sweaty Betty**: great support.\n"
            "- Pros: lots of colours\n\n**Price:** £30–£60\n### Gymshark\nPopular for gym wear.")
    assert visibility.named_brands(text) == ["Adanola", "Sweaty Betty", "Gymshark"]


def test_check_on_sample_answers_records_who_was_named_and_cited(demo):
    shops = [{"domain": "acme.co.uk", "brand": "Acme", "is_you": True},
             {"domain": "wickandwillow.example", "brand": "Wick & Willow"}]
    vis = visibility.check(shops, ["What are the best soy candles to buy in the UK?", "Which brands make the best soy candles?"])
    assert vis["engines"] == ["chatgpt", "gemini", "google_ai_overview"] or set(vis["engines"]) == {"chatgpt", "gemini", "google_ai_overview"}
    assert vis["answers_checked"] == 6 and vis["questions"][0].startswith("What are the best soy candles")
    wick = next(s for s in vis["share"] if s["domain"] == "wickandwillow.example")
    assert wick["mentions"] == 6 and wick["cited"] >= 4
    cell = vis["prompts"][0]["results"]["chatgpt"]
    assert cell["cited_pages"]["wickandwillow.example"] == ["https://wickandwillow.example/collections/soy-candles"]
    assert "The Glow House" in cell["brands"] and "Wick & Willow" not in cell["brands"]
    assert any(b["brand"] == "The Glow House" for b in vis["often_named_elsewhere"])

    tips = visibility.how_to_get_mentioned(vis, ["AI search crawlers are blocked in robots.txt"])
    titles = [t["title"] for t in tips]
    assert titles[0] == "Let AI search tools read your site first"
    assert "Study why AI picks Wick & Willow" in titles
    assert any("wickandwillow.example/collections/soy-candles" in t["detail"] for t in tips)
    assert any(t["title"] == "Answer your buyers' questions on your own pages" for t in tips)


# ---------- weekly tracking: dashboard, email ----------

def _user_with_report(plan="starter"):
    user = db.get_or_create_user("owner@acme.co.uk")
    with db.session() as conn:
        conn.execute("UPDATE users SET plan = ?, store_url = ? WHERE id = ?", (plan, "https://acme.co.uk", user["id"]))
    db.create_report("tok1", "https://acme.co.uk", user["id"])
    db.update_report("tok1", status="done", data={
        "domain": "acme.co.uk", "niche": {"label": "soy candles", "brand_words": ["acme"]},
        "you": {"domain": "acme.co.uk", "site": {"title": "Acme – soy candles", "product_count": 3,
                "sample_products": [{"name": "Lavender Soy Candle"}, {"name": "Fig Soy Candle"}]}},
        "competitors": [{"domain": "wickandwillow.example", "site": {"title": "Wick & Willow"}}],
    })
    db.add_competitor(user["id"], "https://wickandwillow.example", "wickandwillow.example")
    return db.get_user(user["id"])


def test_weekly_run_tracks_share_of_voice_and_goes_in_the_digest(demo):
    user = _user_with_report()
    qs = ai_watch.questions_for(user)
    assert qs and qs[0]["text"] == "What are the best soy candles to buy in the UK?" and qs[0]["source"] == "auto"

    # Last week: you were in one answer, Wick & Willow in none.
    store.add_ai_run(user["id"], {"answers_checked": 4, "engines": ["chatgpt"], "share": [
        {"domain": "acme.co.uk", "is_you": True, "mentions": 1, "answers": 4, "share_pct": 25},
        {"domain": "wickandwillow.example", "is_you": False, "mentions": 0, "answers": 4, "share_pct": 0}],
        "prompts": [{"prompt": qs[0]["text"], "results": {"chatgpt": {"mentioned": ["acme.co.uk"], "cited": []}}}]})
    with db.session() as conn:
        conn.execute("UPDATE ai_visibility_runs SET run_at = '2026-11-27T02:00:00+00:00'")

    assert jobs.queue_ai_checks() == 1
    from app import tasks
    assert tasks.run_pending() >= 1
    s = ai_watch.summary(user)
    assert s["answers"] == 3 * len(qs)  # every question, three engines
    wick = next(x for x in s["share"] if x["domain"] == "wickandwillow.example")
    assert wick["share_pct"] == 100 and wick["change"] == 100
    assert s["you"]["change"] == -25 and s["lost"] == [qs[0]["text"]]
    assert [t["share_pct"] for t in s["trend"]] == [25, 0]
    assert s["advice"]

    subject, html, _ = jobs.build_digest(user)
    assert "Do AI assistants recommend you?" in html and "down 25 points on last week" in html
    assert "No longer recommended for" in html


def test_free_plan_gets_no_weekly_run(demo):
    _user_with_report(plan="free")
    assert jobs.queue_ai_checks() == 0


def test_dashboard_shows_and_edits_questions(demo):
    user = _user_with_report()
    with TestClient(__import__("app.main", fromlist=["app"]).app) as client:
        sign_in(client, user["email"])
        page = client.get("/dashboard").text
        assert "Do AI assistants recommend you?" in page and "What are the best soy candles to buy in the UK?" in page
        client.post("/ai-questions", data={"questions": "Best soy candles for a gift?\nWhere can I buy vegan candles in the UK?"})
        assert [q["text"] for q in store.ai_questions(user["id"])] == ["Best soy candles for a gift?", "Where can I buy vegan candles in the UK?"]
        assert store.ai_questions(user["id"])[0]["source"] == "user"
        r = client.post("/ai-check-now", follow_redirects=False)
        assert r.status_code == 303
        from app import tasks
        tasks.run_pending()
        for _ in range(50):
            if store.ai_runs(user["id"]):
                break
            time.sleep(0.1)
        assert store.ai_runs(user["id"])[0]["result"]["questions"][0] == "Best soy candles for a gift?"
        page = client.get("/dashboard").text
        assert "wickandwillow.example" in page and "How to get mentioned" in page
        r = client.post("/ai-check-now")  # a second check the same day is refused (costs money)
        assert "at most once a day" in r.text
        client.post("/ai-questions/reset")
        assert store.ai_questions(user["id"])[0]["source"] == "auto"
