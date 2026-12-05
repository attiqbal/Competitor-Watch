"""Finding the right competitors: Google redirect parsing, what a shop sells, scoring by market, focus and size,
and the owner confirming, removing or adding competitors."""

import re
import time

import pytest
from fastapi.testclient import TestClient

from app import crawler
from app.intel import dataforseo, discovery, niche


# ---------- Google results behind google.com/goto redirects (seen in live DataForSEO data, Dec 2026) ----------

def test_result_site_reads_the_real_site_behind_google_redirects():
    redirect = "https://google.com/goto?url=CAESWgHEIkXX"
    assert dataforseo.result_site({"domain": "google.com", "url": redirect,
                                   "breadcrumb": "https://padelmarket.com › es-gb › blogs › blog › what-is...",
                                   "website_name": "Padel Market"}) == ("padelmarket.com", "https://padelmarket.com")
    assert dataforseo.result_site({"domain": "google.com", "url": redirect,
                                   "breadcrumb": "https://www.facebook.com · 29 Jul 2026"})[0] == "facebook.com"
    # No usable breadcrumb: a website name that is a domain still works; a plain brand name doesn't.
    assert dataforseo.result_site({"domain": "google.com", "url": redirect, "breadcrumb": "30+ likes · 9 months ago",
                                   "website_name": "padeltennishub.com"})[0] == "padeltennishub.com"
    assert dataforseo.result_site({"domain": "google.com", "url": redirect, "source": "RAVAR Sports"}) == ("", None)
    # Normal results are untouched.
    assert dataforseo.result_site({"domain": "www.tennisnuts.com", "url": "https://www.tennisnuts.com/padel"}) == (
        "tennisnuts.com", "https://www.tennisnuts.com/padel")


def test_serp_uses_real_sites_and_drops_unknown_ones(monkeypatch):
    redirect = "https://google.com/goto?url=x"
    monkeypatch.setattr(dataforseo, "call", lambda *a, **k: {"items": [
        {"type": "organic", "rank_group": 1, "domain": "google.com", "url": redirect, "breadcrumb": "https://runforest.com › collections"},
        {"type": "organic", "rank_group": 2, "domain": "google.com", "url": redirect, "breadcrumb": "1 reaction · 1 year ago"},
        {"type": "organic", "rank_group": 3, "domain": "www.mypadelo.com", "url": "https://www.mypadelo.com/shoes"},
        {"type": "ai_overview", "references": [
            {"domain": "google.com", "url": redirect, "source": "padel.racketz.co"},
            {"domain": "www.google.com", "url": "https://www.google.com/search?q=product"},
        ]},
    ]})
    s = dataforseo.serp("buy padel online")
    assert [(o["rank"], o["domain"]) for o in s["organic"]] == [(1, "runforest.com"), (3, "mypadelo.com")]
    assert [r["domain"] for r in s["ai_overview"]["references"]] == ["padel.racketz.co"]


# ---------- what a shop sells ----------

def test_product_kinds_come_from_the_whole_catalogue():
    names = crawler.product_names_from_urls([f"https://teamsupply.uk/products/{h}" for h in [
        "babolat-air-viper-padel-racket-2024", "head-speed-pro-padel-racket", "bullpadel-vertex-04-padel-racket",
        "adidas-metalbone-padel-racket", "mitre-impel-evo-training-football-size-4", "mitre-delta-max-football",
        "nike-strike-football", "wilson-pro-staff-tennis-racket", "head-speed-tennis-racket", "molten-bg4500-basketball",
        "spalding-tf-basketball", "bullpadel-padel-balls-3-pack", "head-padel-balls",
    ]])
    assert names[0] == "babolat air viper padel racket"
    n = niche.detect({"title": "Team Supply", "product_names": names}, "teamsupply.uk")
    assert n["product_phrases"][:2] == ["padel rackets", "tennis rackets"]
    assert {"footballs", "basketballs", "padel balls"} <= set(n["product_phrases"])
    assert n["label"] == "padel rackets"  # not "training" or "size", as the first live run said
    assert "size" not in n["terms"]


def test_variant_words_and_collection_suffixes_are_not_product_kinds():
    names = ["Short Sleeve Tee - Second Skin", "Fitted Tank - Second Skin", "Single Shoulder Sports Bra",
             "Halter V-neck Sports Bra", "Essential Sports Bra - Black", "Essential Body Tank"]
    assert niche.product_phrases(names, set())[0] == "sports bras"


def test_list_headings_become_searches_and_colon_titles_find_the_brand():
    n = niche.detect({"title": "Mock Test Room: IELTS, PTE, TOEFL, OET", "h1": "IELTS, PTE, TOEFL and OET practice tests"},
                     "mocktestroom.com")
    assert n["product_phrases"][:2] == ["ielts practice tests", "pte practice tests"]
    assert "ielts" not in n["brand_words"] and "mock" in n["brand_words"]


# ---------- scoring ----------

def _fake_search(monkeypatch, *, market=(), overlap=(), serp=(), traffic=None, site_kws=()):
    calls = []
    monkeypatch.setattr(dataforseo, "enabled", lambda: True)
    monkeypatch.setattr(dataforseo, "serp_competitors", lambda kws, limit=100: calls.append(("market", kws)) or list(market))
    monkeypatch.setattr(dataforseo, "competitors", lambda d, limit=30: calls.append(("overlap", d)) or list(overlap))
    monkeypatch.setattr(dataforseo, "site_keywords", lambda d, limit=50: calls.append(("site_kws", d)) or list(site_kws))
    monkeypatch.setattr(dataforseo, "serp", lambda q, depth=20: calls.append(("serp", q)) or {
        "keyword": q, "organic": [{"domain": d, "rank": i + 1, "url": f"https://{d}/"} for i, d in enumerate(serp)],
        "ai_overview": {"present": False, "text": "", "references": []}, "ads_and_shopping": []})
    monkeypatch.setattr(dataforseo, "traffic_estimates", lambda ds: {d: (traffic or {}).get(d, {"traffic": 500, "keywords": 300}) for d in ds})
    return calls


def _m(domain, n, positions=None):
    return {"domain": domain, "keywords_count": n, "avg_position": 8, "visibility": n / 10, "etv_on_keywords": 50,
            "positions": positions or {}}


def test_specialists_near_your_size_beat_giants_and_brand_clashes(monkeypatch):
    """What the first live run got wrong for wavesstudios.com: H&M and Urban Outfitters picked, sites called
    'waves' counted as rivals. Numbers are from that run's DataForSEO data."""
    _fake_search(
        monkeypatch,
        market=[_m("adanola.com", 9, {"sports bras": 4}), _m("aybl.com", 7), _m("hm.com", 8), _m("letwear.co.uk", 3)],
        overlap=[
            {"domain": "hm.com", "traffic": 3_050_559, "keywords": 391_594, "shared_keywords": 8},
            {"domain": "oneractive.com", "traffic": 54_246, "keywords": 4_554, "shared_keywords": 7},
            {"domain": "waves.com", "traffic": 4_224, "keywords": 1_913, "shared_keywords": 13},
            {"domain": "lovewaves.co.uk", "traffic": 581, "keywords": 943, "shared_keywords": 7},
        ],
        traffic={"adanola.com": {"traffic": 228_000, "keywords": 30_000}, "aybl.com": {"traffic": 84_000, "keywords": 9_000},
                 "letwear.co.uk": {"traffic": 221, "keywords": 90}},
    )
    n = {"product_phrases": ["sports bras", "tanks"], "brand_words": ["studios", "waves"], "keywords": []}
    found = discovery.gather("wavesstudios.com", n, [], my_rankings={"one shoulder sports bra": {"rank": 23, "volume": 170}},
                             my_traffic=28)
    domains = [c["domain"] for c in found["candidates"]]
    excluded = {e["domain"]: e["reason"] for e in found["excluded"]}
    assert "hm.com" not in domains and "much bigger" in excluded["hm.com"]
    assert "waves.com" not in domains and "brand name" in excluded["waves.com"]
    assert "lovewaves.co.uk" in excluded
    # Niche specialists in your league first; a near-size shop with less market reach after them.
    assert set(domains[:3]) == {"adanola.com", "aybl.com", "oneractive.com"}
    assert set(domains) == {"adanola.com", "aybl.com", "oneractive.com", "letwear.co.uk"}
    assert found["market_keywords"][:2] == ["sports bras", "tanks"]


def test_a_shop_with_no_rankings_still_gets_competitors(monkeypatch):
    """teamsupply.uk ranks for nothing yet, so search overlap finds nobody; the market searches still do."""
    calls = _fake_search(monkeypatch, market=[_m("centralsports.co.uk", 6), _m("tennis-point.co.uk", 5)],
                         serp=["padelmarket.com", "amazon.co.uk", "playtomic.com"],
                         site_kws=[{"keyword": "padel racket sale", "volume": 90}])
    n = {"product_phrases": ["padel rackets", "tennis rackets", "footballs"], "brand_words": ["team", "supply"]}
    found = discovery.gather("teamsupply.uk", n, [], my_rankings={}, my_traffic=0)
    assert ("overlap", "teamsupply.uk") not in calls  # nothing to overlap with: don't pay for it
    assert ("site_kws", "teamsupply.uk") in calls
    assert [q for kind, q in calls if kind == "serp"] == ["padel rackets", "tennis rackets"]
    assert "padel racket sale" in found["market_keywords"]
    domains = [c["domain"] for c in found["candidates"]]
    assert {"centralsports.co.uk", "tennis-point.co.uk", "padelmarket.com"} <= set(domains)
    assert not {"amazon.co.uk", "playtomic.com"} & set(domains)


def test_removed_competitors_stay_removed_and_confirmed_lists_skip_discovery(monkeypatch):
    calls = _fake_search(monkeypatch, market=[_m("rival.co.uk", 5), _m("other.co.uk", 4)])
    n = {"product_phrases": ["soy candles"], "brand_words": []}
    found = discovery.gather("me.co.uk", n, [], my_rankings={}, blocked=["rival.co.uk"])
    assert [c["domain"] for c in found["candidates"]] == ["other.co.uk"]
    assert {"domain": "rival.co.uk", "reason": "you removed it"} in found["excluded"]

    calls.clear()
    found = discovery.gather("me.co.uk", n, [{"domain": "mine.co.uk", "url": "https://mine.co.uk"}], auto=False)
    assert [c["domain"] for c in found["candidates"]] == ["mine.co.uk"]
    assert {kind for kind, _ in calls} == {"serp"}  # only the live search the AI check reuses
    assert found["serps"]


def test_size_and_focus_scales():
    assert discovery._size_fit(5000, 28) == discovery._size_fit(84_000, 28) == 1  # in a tiny shop's league
    assert 0.7 < discovery._size_fit(228_000, 28) < 1
    assert discovery._size_fit(30_000_000, 28) == 0
    assert discovery._size_fit(5, 28) < 0.2
    assert discovery._focus(7, 4554) > 0.6 > discovery._focus(8, 391_594)


# ---------- the owner confirms, removes or adds competitors ----------

@pytest.mark.usefixtures("shop")
def test_owner_can_change_competitors_and_the_report_is_rebuilt(shop):
    from tests.conftest import FakeShop
    shop.set_product("lavender", "Lavender Candle", "20.00")
    rival, other = FakeShop(title="Rival Candles"), FakeShop(title="Other Candles")
    rival.set_product("oud", "Oud Candle", "30.00")
    try:
        with TestClient(app) as client:
            r = client.post("/analyse", data={"url": shop.url, "competitors": rival.url}, follow_redirects=False)
            report_url = r.headers["location"]
            page = _wait(client, report_url)
            assert "Are these the right competitors?" in page
            rival_domain = crawler.domain_of(rival.url)
            assert f'name="keep" value="{rival_domain}" checked' in page

            # Someone else with the link can't change it.
            from app import security
            real_ip = security.client_ip
            security.client_ip = lambda request: "203.0.113.9"
            try:
                r = client.post(report_url + "/competitors", data={"extra": other.url})
            finally:
                security.client_ip = real_ip
            assert r.status_code == 403 and "Only the person who ran this report" in r.text

            # Bad address: friendly error, nothing rebuilt.
            r = client.post(report_url + "/competitors", data={"keep": [rival_domain], "extra": "not a site"})
            assert r.status_code == 400 and "look right" in r.text

            # Swap the rival for another shop.
            r = client.post(report_url + "/competitors", data={"extra": other.url}, follow_redirects=False)
            assert r.status_code == 303
            page = _wait(client, report_url)
            assert "Your chosen competitors" in page
            other_domain = crawler.domain_of(other.url)
            assert f'name="keep" value="{other_domain}" checked' in page
            assert f'value="{rival_domain}" checked' not in page
            assert "You removed:" in page and rival_domain in page
    finally:
        rival.close()
        other.close()


def _wait(client, url):
    page = ""
    for _ in range(80):
        page = client.get(url).text
        if "You vs your competitors" in page or "didn't work" in page:
            break
        time.sleep(0.2)
    assert "You vs your competitors" in page, re.sub(r"\s+", " ", page)[:500]
    return page


from app.main import app  # noqa: E402


def test_units_are_not_product_kinds_and_reasons_skip_shared_brands():
    """From the live teamsupply.uk run: 'bottle ozs' as a product kind, 'sells similar things (head)'."""
    names = ["nike water bottle 16 oz", "nike water bottle 24oz", "camelbak water bottle 750 ml"]
    assert niche.product_phrases(names, set()) == ["water bottles"]
    c = {"domain": "racketworld.co.uk", "found_by": ["market"], "niche": {"terms": ["head", "racket"]}}
    mine = {"terms": ["head", "racket"], "product_phrases": ["tennis rackets"]}
    why = discovery.explain(c, mine, 2)
    assert "racket" in why and "head" not in why
