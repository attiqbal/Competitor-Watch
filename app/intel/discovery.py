"""Find a store's real competitors and say why each one counts.

Three sources, merged:
1. search overlap  - sites that rank for the same Google searches (DataForSEO Labs competitors_domain)
2. live results    - sites that show up when shoppers search the store's niche today (Google SERP)
3. the owner       - competitors typed in by hand always come first

Marketplaces, social networks, publishers and review sites are dropped. After each candidate's site
is read, candidates that don't sell similar things are pushed down, so the list ends up being shops
a customer would actually choose between.
"""

from __future__ import annotations

import logging
import re

from app.intel import dataforseo, niche as niche_mod

log = logging.getLogger(__name__)

NOT_COMPETITORS = {
    "amazon.co.uk", "amazon.com", "ebay.co.uk", "ebay.com", "etsy.com", "wikipedia.org", "youtube.com",
    "reddit.com", "facebook.com", "instagram.com", "pinterest.com", "pinterest.co.uk", "tiktok.com",
    "argos.co.uk", "johnlewis.com", "tesco.com", "asda.com", "sainsburys.co.uk", "boots.com", "superdrug.com",
    "next.co.uk", "very.co.uk", "temu.com", "aliexpress.com", "walmart.com", "google.com", "google.co.uk",
    "bbc.co.uk", "theguardian.com", "telegraph.co.uk", "independent.co.uk", "dailymail.co.uk", "which.co.uk",
    "trustpilot.com", "x.com", "twitter.com", "linkedin.com", "quora.com", "notonthehighstreet.com",
    "marksandspencer.com", "debenhams.com", "wayfair.co.uk", "ikea.com", "bandq.co.uk", "diy.com",
    "lookfantastic.com", "cultbeauty.co.uk", "asos.com", "zalando.co.uk", "shein.com", "shein.co.uk",
    "vogue.co.uk", "elle.com", "cosmopolitan.com", "goodhousekeeping.com", "independent.co.uk", "mumsnet.com",
    "shopify.com", "wix.com", "squarespace.com", "medium.com", "wikihow.com", "yell.com",
}
PUBLISHER_HINTS = re.compile(r"(news|magazine|blog|review|reviews|forum|wiki|guide|deals|voucher|discount|coupon)", re.I)
NON_SHOP_TLDS = (".gov.uk", ".ac.uk", ".nhs.uk", ".gov", ".edu", ".org.uk", ".org")


def excluded(domain: str, own: str) -> str | None:
    """Reason a domain is not a competitor, or None if it may be one."""
    d = domain.lower()
    if not d or d == own or d.endswith("." + own) or own.endswith("." + d):
        return "your own site"
    if d in NOT_COMPETITORS or any(d.endswith("." + x) for x in NOT_COMPETITORS):
        return "marketplace, big retailer or review site"
    if d.endswith(NON_SHOP_TLDS):
        return "not a shop"
    if PUBLISHER_HINTS.search(d.split(".")[0]):
        return "publisher or review site"
    return None


def gather(domain: str, niche: dict, manual: list[dict] | None = None, max_searches: int = 3) -> dict:
    """Collect candidates from every source. Returns {"candidates": [...], "serps": [...], "excluded": [...], "errors": [...]}.

    The SERPs are returned too: the AI-visibility check reuses their AI Overviews instead of paying twice."""
    cands: dict[str, dict] = {}
    excluded_list: list[dict] = []
    errors: list[str] = []

    def cand(d: str) -> dict:
        return cands.setdefault(d, {"domain": d, "found_by": [], "serp_hits": [], "shared_keywords": 0})

    for i, m in enumerate(manual or []):
        c = cand(m["domain"])
        c.update({k: v for k, v in m.items() if v is not None})
        c["found_by"].append("manual")
        c["manual_order"] = i

    serps: list[dict] = []
    if dataforseo.enabled():
        try:
            for row in dataforseo.competitors(domain):
                why_not = excluded(row["domain"], domain)
                if why_not:
                    excluded_list.append({"domain": row["domain"], "reason": why_not})
                    continue
                c = cand(row["domain"])
                for k, v in row.items():
                    if k == "shared_keywords" or c.get(k) is None:
                        c[k] = v
                c["found_by"].append("search")
        except dataforseo.BudgetExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 - one source failing shouldn't stop discovery
            log.info("competitors_domain failed: %s", exc)
            errors.append(f"Search-overlap data unavailable ({exc}).")

        for q in (niche.get("seed_searches") or [])[:max_searches]:
            try:
                s = dataforseo.serp(q)
            except dataforseo.BudgetExceeded:
                raise
            except Exception as exc:  # noqa: BLE001
                log.info("SERP failed for %s: %s", q, exc)
                errors.append(f"Live Google results unavailable for '{q}' ({exc}).")
                continue
            serps.append(s)
            for row in s["organic"]:
                if not row.get("rank") or row["rank"] > 20:
                    continue
                why_not = excluded(row["domain"], domain)
                if why_not:
                    if not any(e["domain"] == row["domain"] for e in excluded_list):
                        excluded_list.append({"domain": row["domain"], "reason": why_not})
                    continue
                c = cand(row["domain"])
                if not any(h["search"] == q for h in c["serp_hits"]):
                    c["serp_hits"].append({"search": q, "rank": row["rank"], "url": row.get("url")})
                if "serp" not in c["found_by"]:
                    c["found_by"].append("serp")

    out = list(cands.values())
    n_searches = max(len(serps), 1)
    max_shared = max([c.get("shared_keywords") or 0 for c in out] + [1])
    for c in out:
        s_labs = (c.get("shared_keywords") or 0) / max_shared
        s_serp = len(c["serp_hits"]) / n_searches
        ranks = [h["rank"] for h in c["serp_hits"]]
        s_rank = (21 - sum(ranks) / len(ranks)) / 20 if ranks else 0
        c["prescore"] = 1.0 if "manual" in c["found_by"] else round(0.5 * s_labs + 0.4 * s_serp + 0.1 * s_rank, 3)
    out.sort(key=lambda c: (-(c["prescore"]), c.get("manual_order", 99)))
    return {"candidates": out, "serps": serps, "excluded": excluded_list, "errors": errors}


def finalize(candidates: list[dict], your_niche: dict, n_searches: int, limit: int = 5) -> list[dict]:
    """Score candidates after their sites were read (each has "site" and "niche"), explain each, keep the best."""
    for c in candidates:
        site = c.get("site") or {}
        sim = niche_mod.similarity(your_niche, c.get("niche") or {})
        is_store = bool(site.get("product_count") or site.get("products_with_price_data"))
        c["niche_overlap"] = sim
        c["is_store"] = is_store if not site.get("error") else None
        if "manual" in c["found_by"]:
            relevance = 100
        else:
            fit = min(sim * 3, 1.0) if not site.get("error") else 0.5
            relevance = 100 * (0.6 * c.get("prescore", 0) + 0.4 * fit)
            if c["is_store"] is False:
                relevance *= 0.5
        c["relevance"] = int(round(relevance))
        c["why_competitor"] = explain(c, your_niche, n_searches)
    ranked = sorted(candidates, key=lambda c: (-c["relevance"], c.get("manual_order", 99)))
    # Drop weak, unrelated sites unless the owner added them.
    keep = [c for c in ranked if "manual" in c["found_by"] or c["relevance"] >= 20]
    return keep[:limit]


def explain(c: dict, your_niche: dict, n_searches: int) -> str:
    parts = []
    if "manual" in c["found_by"]:
        parts.append("You added this competitor")
    if c.get("shared_keywords"):
        parts.append(f"ranks for {c['shared_keywords']:,} of the same Google searches as you")
    hits = c.get("serp_hits") or []
    if hits:
        best = min(hits, key=lambda h: h["rank"])
        parts.append(f"shows up in {len(hits)} of {n_searches} searches for your products (#{best['rank']} for \"{best['search']}\")")
    shared_terms = [t for t in (your_niche.get("terms") or []) if t in set((c.get("niche") or {}).get("terms") or [])]
    if shared_terms:
        parts.append("sells similar things (" + ", ".join(shared_terms[:3]) + ")")
    if not parts:
        return "Appears alongside you in Google."
    text = "; ".join(parts)
    return text[0].upper() + text[1:] + "."
