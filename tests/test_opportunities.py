"""Best-opportunities list and the cleaned "missed searches", using shapes and keywords from the
first live DataForSEO run (wavesstudios.com, mocktestroom.com, Dec 2026)."""

from app.intel import opportunities as op
from app.intel.report import rank_gaps

WAVES_SITE = {
    "title": "WAVES STUDIOS", "h1": "SHOP 40% OFF", "meta_description": "The uniform for modern living.",
    "sample_products": [
        {"name": "Single Shoulder Sports Bra", "url": "https://www.wavesstudios.com/products/single-shoulder-sports-bra"},
        {"name": "Halter V-neck Sports Bra", "url": "https://www.wavesstudios.com/products/halter-sports-bra"},
        {"name": "Men Oversized Vintage Tee", "url": "https://www.wavesstudios.com/products/men-oversized-tee"},
        {"name": "Essential Body Tank Top", "url": "https://www.wavesstudios.com/products/essential-body-tank"},
        {"name": "Essential Shorts", "url": "https://www.wavesstudios.com/products/essential-shorts"},
    ],
}
WAVES_NICHE = {"label": "sport bra", "terms": ["bra", "sport", "wave", "studio", "short", "tank"], "brand_words": ["studios", "waves"]}
P = "https://www.wavesstudios.com"
WAVES_RANKS = {
    "wave studio": {"rank": 2, "volume": 480, "intent": "navigational", "url": P + "/"},
    "returns studio": {"rank": 24, "volume": 390, "intent": "informational", "url": P + "/policies/refund-policy"},
    "v neck sports bra": {"rank": 30, "volume": 210, "intent": "transactional", "url": P + "/products/halter-sports-bra"},
    "one shoulder sports bra": {"rank": 23, "volume": 170, "intent": "transactional", "url": P + "/products/single-shoulder-sports-bra"},
    "sport bra one shoulder": {"rank": 18, "volume": 170, "intent": "transactional", "url": P + "/products/single-shoulder-sports-bra"},
    "vintage oversized t-shirts": {"rank": 16, "volume": 140, "intent": "transactional", "url": P + "/products/men-oversized-tee"},
    "vintage oversize t shirt": {"rank": 29, "volume": 140, "intent": "transactional", "url": P + "/products/men-oversized-tee"},
    "waves store": {"rank": 25, "volume": 110, "intent": "navigational", "url": P + "/"},
    "wave studios london": {"rank": 18, "volume": 70, "intent": "informational", "url": P + "/"},
    "waves order": {"rank": 12, "volume": 50, "intent": "informational", "url": P + "/pages/track-your-order"},
}


def gap(kw, vol, rank, url, intent="transactional", diff=30):
    return {"keyword": kw, "volume": vol, "rank": rank, "url": url, "intent": intent, "difficulty": diff}


WAVES_GAP_ROWS = {
    "hm.com": [
        gap("h&m", 1830000, 1, "https://www2.hm.com/en_gb/index.html", "navigational"),
        gap("h and m", 550000, 1, "https://www2.hm.com/en_gb/index.html", "informational"),
        gap("halloween costume", 165000, 16, "https://www2.hm.com/en_gb/kids/halloween/costumes.html"),
        gap("boxers", 201000, 15, "https://www2.hm.com/en_gb/men/underwear.html"),
    ],
    "urbanoutfitters.com": [
        gap("champion", 1000000, 20, "https://www.urbanoutfitters.com/en-gb/brands/champion", "informational"),
        gap("urban outfitter", 673000, 1, "https://www.urbanoutfitters.com/en-gb/", "informational"),
        gap("men's shorts", 49500, 18, "https://www.urbanoutfitters.com/en-gb/mens-shorts"),
    ],
    "gymshark.com": [
        gap("gymshark's", 823000, 2, "https://uk.gymshark.com/", "informational"),
        gap("gym bags", 33100, 1, "https://uk.gymshark.com/collections/bags"),
        gap("tank top", 40500, 9, "https://uk.gymshark.com/collections/tanks/mens"),
        gap("tank tops", 40500, 4, "https://uk.gymshark.com/collections/tanks/mens"),
        gap("sports bra", 33100, 4, "https://uk.gymshark.com/collections/sports-bras/womens"),
        gap("sport bras", 33100, 2, "https://uk.gymshark.com/collections/sports-bras/womens"),
    ],
}


def _waves():
    own = op.own_brand_stems("wavesstudios.com", WAVES_NICHE["brand_words"], WAVES_SITE)
    brands = own | {b for d in WAVES_GAP_ROWS for b in op.brand_stems(d, ["Urban Outfitters"] if d.startswith("urban") else [])}
    vocab = op.vocabulary(WAVES_NICHE, WAVES_SITE, list(WAVES_RANKS), own)
    gaps, dropped = op.clean_gaps(WAVES_GAP_ROWS, you="wavesstudios.com", my_rankings=WAVES_RANKS, vocab=vocab, brands=brands, own_brands=own)
    return own, vocab, rank_gaps(gaps, limit=None), dropped


def test_missed_searches_drop_brands_and_off_topic_searches():
    _, _, gaps, dropped = _waves()
    kws = {g["keyword"] for g in gaps}
    for brand in ("h&m", "h and m", "champion", "urban outfitter", "gymshark's"):
        assert brand not in kws
    for off in ("halloween costume", "boxers", "gym bags"):  # nothing to do with what the shop sells
        assert off not in kws
    assert {"men's shorts", "tank top", "sports bra"} <= kws
    assert dropped["brand"] == 4 and dropped["off_topic"] == 4  # "h and m" goes as off-topic: "hm" is too short to match as a name
    assert all(0 <= g["opportunity"] <= 100 for g in gaps) and max(g["opportunity"] for g in gaps) == 100


def test_own_brand_words_are_not_product_words():
    own, vocab, _, _ = _waves()
    assert {"wave", "studio"} <= own
    assert op.is_own_brand("wave studios london", "wavesstudios.com", own)
    assert op.is_own_brand("a wave studio", "wavesstudios.com", own)
    assert not op.is_own_brand("vintage oversized t-shirts", "wavesstudios.com", own)
    # mocktestroom.com: niche detection called "ielts" and "mock" brand words; they're what the site sells.
    site = {"h1": "IELTS, PTE, TOEFL and OET practice tests", "meta_description": "IELTS, PTE, TOEFL, OET mock tests with real-time grading."}
    own = op.own_brand_stems("mocktestroom.com", ["ielts", "mock", "oet", "pte", "room", "test", "toefl"], site)
    assert "ielt" not in own and "mock" not in own and "room" in own
    assert not op.is_own_brand("ielts mock test", "mocktestroom.com", own)
    assert op.is_own_brand("mock test room", "mocktestroom.com", own)


def test_striking_distance_leads_and_variants_are_grouped():
    own, vocab, gaps, _ = _waves()
    opps = op.build(domain="wavesstudios.com", my_rankings=WAVES_RANKS, gaps=gaps, own_brands=own, site=WAVES_SITE, vocab=vocab)
    kinds = [o["kind"] for o in opps]
    assert kinds == sorted(kinds, key=op.KIND_ORDER.get)  # easiest kind first
    striking = [o for o in opps if o["kind"] == "striking"]
    kws = [o["keyword"] for o in striking]
    assert "vintage oversized t-shirts" in kws and "v neck sports bra" in kws
    # brand searches, navigational searches and policy / order-tracking pages aren't opportunities
    assert not {"wave studio", "waves store", "wave studios london", "returns studio", "waves order"} & set(kws)
    # reworded variants share one entry and one volume figure
    tee = next(o for o in striking if o["keyword"] == "vintage oversized t-shirts")
    assert [r["keyword"] for r in tee["related"]] == ["vintage oversize t shirt"]
    assert "one shoulder sports bra" in [r["keyword"] for o in striking for r in o["related"]]
    assert tee["your_rank"] == 16 and tee["target_rank"] == 3
    assert tee["visits_gain"] == round(140 * (op.ctr(3) - op.ctr(16)))
    assert "/products/men-oversized-tee" in tee["action"] and "onto page one" in tee["action"]


def test_rival_kinds_and_actions():
    own, vocab, gaps, _ = _waves()
    opps = op.build(domain="wavesstudios.com", my_rankings=WAVES_RANKS, gaps=gaps, own_brands=own, site=WAVES_SITE, vocab=vocab)
    shorts = next(o for o in opps if o["keyword"] == "men's shorts")
    assert shorts["kind"] == "weak_rivals" and shorts["rivals"][0] == {"domain": "urbanoutfitters.com", "rank": 18, "url": "https://www.urbanoutfitters.com/en-gb/mens-shorts"}
    assert "urbanoutfitters.com/en-gb/mens-shorts (#18)" in shorts["action"]
    bra = next(o for o in opps if o["kind"] == "gap" and "bra" in o["keyword"])
    assert bra["page"] and "/products/" in bra["page"]  # points at the shop's own sports-bra page
    assert bra["action"].startswith("Target it with /products/")


def test_mocktestroom_competitor_weak_searches():
    """bestmytest.com is only 13th-17th for the main IELTS test searches: the first page is open."""
    site = {"h1": "IELTS, PTE, TOEFL and OET practice tests", "meta_description": "IELTS, PTE, TOEFL, OET mock tests with real-time grading and a score plan."}
    niche = {"terms": ["practice", "test", "listening"], "brand_words": ["ielts", "mock", "room", "test", "toefl"]}
    ranks = {"ielts practice listening": {"rank": 29, "volume": 210, "intent": "informational", "url": "https://mocktestroom.com/ielts-listening-practice"}}
    rows = {"bestmytest.com": [
        gap("practice test ielts", 1900, 16, "https://www.bestmytest.com/ielts/practice-test", "informational", 30),
        gap("ielts online test", 1600, 13, "https://www.bestmytest.com/ielts/test", "informational", 35),
        gap("ielts exam online test", 1600, 16, "https://www.bestmytest.com/ielts/test", "informational", 35),
        gap("gmat practice exam", 590, 10, "https://www.bestmytest.com/gmat/test", "informational", 30),
        gap("bestmytest", 300, 1, "https://www.bestmytest.com/", "navigational", 10),
    ], "test-english.com": [
        gap("listening", 22200, 2, "https://test-english.com/listening/", "informational", 40),
        gap("online grammar checker", 90500, 17, "https://test-english.com/grammar-points/", "informational", 50),
    ]}
    own = op.own_brand_stems("mocktestroom.com", niche["brand_words"], site)
    brands = own | op.brand_stems("bestmytest.com") | op.brand_stems("test-english.com")
    vocab = op.vocabulary(niche, site, list(ranks), own)
    gaps, _ = op.clean_gaps(rows, you="mocktestroom.com", my_rankings=ranks, vocab=vocab, brands=brands, own_brands=own)
    assert {g["keyword"] for g in gaps} == {"practice test ielts", "ielts online test", "ielts exam online test"}
    opps = op.build(domain="mocktestroom.com", my_rankings=ranks, gaps=rank_gaps(gaps, limit=None), own_brands=own, site=site, vocab=vocab)
    assert opps[0]["kind"] == "striking" and opps[0]["keyword"] == "ielts practice listening"
    weak = [o for o in opps if o["kind"] == "weak_rivals"]
    assert [o["keyword"] for o in weak] == ["practice test ielts", "ielts online test"]
    assert [r["keyword"] for r in weak[1]["related"]] == ["ielts exam online test"]


def test_no_rankings_no_rivals_gives_empty_list():
    assert op.build(domain="teamsupply.uk", my_rankings={}, gaps=[], own_brands=set(), site={}, vocab=set()) == []


def test_report_view_leads_with_opportunities():
    from app.report_view import build
    own, vocab, gaps, dropped = _waves()
    opps = op.build(domain="wavesstudios.com", my_rankings=WAVES_RANKS, gaps=gaps, own_brands=own, site=WAVES_SITE, vocab=vocab)
    v = build({"domain": "wavesstudios.com", "search_data": True, "you": {"domain": "wavesstudios.com", "ranks": WAVES_RANKS},
               "opportunities": opps, "keyword_gaps": gaps[:15], "keyword_gaps_dropped": dropped})
    assert v["opps"]["list"][0]["label"] == "Nearly there"
    assert v["opps"]["quick_gain"] == sum(o["visits_gain"] for o in opps if o["kind"] == "striking")
    assert v["opps"]["list"][0]["page_path"].startswith("/products/")
