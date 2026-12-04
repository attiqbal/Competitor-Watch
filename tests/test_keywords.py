from app import seo
import app.seo.dataforseo  # noqa: F401


def test_keyword_changes_and_gaps():
    old = {"soy candles": {"rank": 14, "volume": 900}, "gift candles": {"rank": 2, "volume": 400}}
    new = {"soy candles": {"rank": 6, "volume": 900}, "candle making kit": {"rank": 4, "volume": 300}}
    kinds = sorted(c["kind"] for c in seo.keyword_changes(old, new))
    assert kinds == ["keyword_lost", "keyword_new_top10", "keyword_up"]
    assert seo.keyword_changes(None, new) == []

    gaps = seo.keyword_gaps({"soy candles": {"rank": 5}}, {"rival.co.uk": new})
    assert [g["keyword"] for g in gaps] == ["candle making kit"]


def test_find_competitors_parses_dataforseo(monkeypatch):
    items = [
        {"domain": "acme.co.uk", "intersections": 500, "avg_position": 8.2,
         "full_domain_metrics": {"organic": {"etv": 1200.4, "count": 800, "pos_1": 10, "pos_2_3": 20, "pos_4_10": 50}}},
        {"domain": "www.amazon.co.uk", "intersections": 400, "full_domain_metrics": {"organic": {"etv": 9e9}}},
        {"domain": "www.glowco.co.uk", "intersections": 120, "avg_position": 11.46,
         "full_domain_metrics": {"organic": {"etv": 3400, "count": 1500, "pos_1": 30, "pos_2_3": 40, "pos_4_10": 100}}},
    ]
    monkeypatch.setattr(seo.dataforseo, "_post", lambda path, task: items)
    me, comps = seo.find_competitors("acme.co.uk")
    assert me["traffic"] == 1200 and me["top3"] == 30 and me["top10"] == 80
    assert [c["domain"] for c in comps] == ["glowco.co.uk"]
    assert comps[0]["shared_keywords"] == 120 and comps[0]["avg_position"] == 11.5
