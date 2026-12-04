"""DataForSEO: find competitors, compare search performance, track keyword rankings.

Docs: https://docs.dataforseo.com/v3/dataforseo_labs/google/competitors_domain/live/
Set DATAFORSEO_SANDBOX=1 to use the free sandbox (dummy data, real response shape).
"""

from __future__ import annotations

import logging

import httpx

from app import config

log = logging.getLogger(__name__)

# Marketplaces and giant sites that rank for everything; not useful as "competitors".
NOT_COMPETITORS = {
    "amazon.co.uk", "amazon.com", "ebay.co.uk", "ebay.com", "etsy.com", "wikipedia.org", "youtube.com",
    "reddit.com", "facebook.com", "instagram.com", "pinterest.com", "pinterest.co.uk", "tiktok.com",
    "argos.co.uk", "johnlewis.com", "tesco.com", "asda.com", "sainsburys.co.uk", "boots.com",
    "next.co.uk", "very.co.uk", "temu.com", "aliexpress.com", "walmart.com", "google.com", "bbc.co.uk",
    "theguardian.com", "which.co.uk", "trustpilot.com", "x.com", "twitter.com", "linkedin.com", "quora.com",
}


def enabled() -> bool:
    return bool(config.DATAFORSEO_LOGIN and config.DATAFORSEO_PASSWORD)


def _base() -> str:
    sandbox = config.env("DATAFORSEO_SANDBOX") == "1"
    return "https://sandbox.dataforseo.com/v3" if sandbox else "https://api.dataforseo.com/v3"


def _post(path: str, task: dict) -> list[dict]:
    """Run one live task and return its result items (empty list if none)."""
    resp = httpx.post(
        f"{_base()}/{path}",
        json=[task],
        auth=(config.DATAFORSEO_LOGIN, config.DATAFORSEO_PASSWORD),
        timeout=60,
    )
    resp.raise_for_status()
    body = resp.json()
    tasks = body.get("tasks") or []
    if not tasks:
        raise RuntimeError(f"DataForSEO: {body.get('status_message')}")
    t = tasks[0]
    if t.get("status_code") != 20000:
        raise RuntimeError(f"DataForSEO: {t.get('status_message')}")
    result = t.get("result") or []
    if not result:
        return []
    return result[0].get("items") or []


def _loc() -> dict:
    return {"location_code": config.DATAFORSEO_LOCATION_CODE, "language_code": "en"}


def _organic(metrics: dict | None) -> dict:
    o = ((metrics or {}).get("organic")) or {}
    top3 = (o.get("pos_1") or 0) + (o.get("pos_2_3") or 0)
    return {
        "traffic": round(o.get("etv") or 0),
        "keywords": o.get("count") or 0,
        "top3": top3,
        "top10": top3 + (o.get("pos_4_10") or 0),
    }


def domain_overview(domain: str) -> dict:
    items = _post("dataforseo_labs/google/domain_rank_overview/live", {"target": domain, **_loc()})
    return _organic(items[0].get("metrics") if items else None)


def find_competitors(domain: str, limit: int = 5) -> tuple[dict, list[dict]]:
    """Return (your metrics, competitors) for a domain.

    Each competitor: {domain, traffic, keywords, top3, top10, shared_keywords, avg_position}.
    """
    items = _post(
        "dataforseo_labs/google/competitors_domain/live",
        {
            "target": domain,
            **_loc(),
            "item_types": ["organic"],
            "exclude_top_domains": True,
            "limit": 30,
        },
    )
    me = None
    competitors = []
    for it in items:
        d = (it.get("domain") or "").lower()
        if d.startswith("www."):
            d = d[4:]
        row = {
            "domain": d,
            **_organic(it.get("full_domain_metrics")),
            "shared_keywords": it.get("intersections") or 0,
            "avg_position": round(it.get("avg_position") or 0, 1),
        }
        if d == domain:
            me = row
        elif d and d not in NOT_COMPETITORS and not any(d.endswith("." + x) for x in NOT_COMPETITORS):
            competitors.append(row)
    if me is None:
        me = {"domain": domain, **domain_overview(domain), "shared_keywords": None, "avg_position": None}
    return me, competitors[:limit]


def ranked_keywords(domain: str, limit: int = 100) -> dict[str, dict]:
    """{keyword: {"rank": int, "volume": int, "url": str}} for the domain's top keywords by volume."""
    items = _post(
        "dataforseo_labs/google/ranked_keywords/live",
        {
            "target": domain,
            **_loc(),
            "limit": limit,
            "order_by": ["keyword_data.keyword_info.search_volume,desc"],
            "filters": ["ranked_serp_element.serp_item.rank_group", "<=", 30],
        },
    )
    out = {}
    for it in items:
        kd = it.get("keyword_data") or {}
        kw = kd.get("keyword")
        serp = ((it.get("ranked_serp_element") or {}).get("serp_item")) or {}
        if not kw:
            continue
        out[kw] = {
            "rank": serp.get("rank_group"),
            "volume": (kd.get("keyword_info") or {}).get("search_volume") or 0,
            "url": serp.get("url") or serp.get("relative_url"),
        }
    return out


def keyword_gaps(mine: dict[str, dict], theirs_by_domain: dict[str, dict[str, dict]], limit: int = 15) -> list[dict]:
    """Keywords a competitor ranks top 10 for where you are missing or below 20."""
    gaps: dict[str, dict] = {}
    for comp, kws in theirs_by_domain.items():
        for kw, info in kws.items():
            if not info.get("rank") or info["rank"] > 10:
                continue
            my_rank = (mine.get(kw) or {}).get("rank")
            if my_rank and my_rank <= 20:
                continue
            g = gaps.setdefault(kw, {"keyword": kw, "volume": info["volume"], "your_rank": my_rank, "competitors": []})
            g["competitors"].append({"domain": comp, "rank": info["rank"]})
    return sorted(gaps.values(), key=lambda g: g["volume"] or 0, reverse=True)[:limit]


def keyword_changes(old: dict[str, dict] | None, new: dict[str, dict], min_volume: int = 50) -> list[dict]:
    """Ranking moves worth telling a merchant about, between two weekly snapshots."""
    if old is None:
        return []
    changes = []
    for kw, info in new.items():
        if (info.get("volume") or 0) < min_volume or not info.get("rank"):
            continue
        before = (old.get(kw) or {}).get("rank")
        now_rank = info["rank"]
        if before is None and now_rank <= 10:
            changes.append({"kind": "keyword_new_top10", "summary": f'Now ranks #{now_rank} on Google for "{kw}" ({info["volume"]:,} searches/month)', "old": None, "new": now_rank})
        elif before and before > 10 and now_rank <= 10:
            changes.append({"kind": "keyword_up", "summary": f'Moved up from #{before} to #{now_rank} for "{kw}" ({info["volume"]:,} searches/month)', "old": before, "new": now_rank})
        elif before and before <= 3 and now_rank > 10:
            changes.append({"kind": "keyword_down", "summary": f'Dropped from #{before} to #{now_rank} for "{kw}"', "old": before, "new": now_rank})
    for kw, info in old.items():
        if kw not in new and (info.get("rank") or 99) <= 5 and (info.get("volume") or 0) >= min_volume:
            changes.append({"kind": "keyword_lost", "summary": f'No longer in the top 30 for "{kw}" (was #{info["rank"]})', "old": info["rank"], "new": None})
    for c in changes:
        c["category"] = "keywords"
    return changes
