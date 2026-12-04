"""Find a store's real competitors and say why each one counts.

Sources, merged:
1. the owner       - competitors typed in by hand always come first; ones they removed never come back
2. market searches - sites that rank across the searches for what the store sells (its product kinds and its
                     own non-brand searches), from DataForSEO Labs serp_competitors. Works even for a brand-new
                     shop that ranks for nothing yet.
3. search overlap  - sites that rank for the same Google searches as the store (Labs competitors_domain)
4. live results    - sites on Google today for the store's main product searches (live SERP)

Then each candidate is sized (monthly Google visits) and scored on three things: how much of your market it
covers, how focused it is on that market (a specialist, not a department store that happens to rank), and how
close it is to your size. Marketplaces, publishers, giants many times your size and sites that only share your
brand name are set aside with a reason, so the owner can still add them back.
"""

from __future__ import annotations

import logging
import math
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
    "vogue.co.uk", "elle.com", "cosmopolitan.com", "goodhousekeeping.com", "mumsnet.com",
    "shopify.com", "wix.com", "squarespace.com", "medium.com", "wikihow.com", "yell.com",
    "weebly.com", "wordpress.com", "blogspot.com", "vinted.co.uk", "vinted.com", "lyst.co.uk", "lyst.com",
    "depop.com", "fashiola.co.uk", "pricespy.co.uk", "idealo.co.uk", "playtomic.com", "mirror.co.uk", "thesun.co.uk", "standard.co.uk", "pressreader.com", "forbes.com", "britannica.com",
    "cambridge.org", "oed.com",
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


BRAND_MIN = 4  # brand words shorter than this ("go", "the") match too much

# A site this big and this many times your size is an all-rounder (H&M, ASOS), not a rival you can learn from.
GIANT_VISITS = 250_000
GIANT_RATIO = 50


def _brand_stems(domain: str, niche: dict) -> set[str]:
    """Your brand's distinctive words. Words that also describe what you sell ("test" in Mock Test Room) are
    left out, or every rival selling tests would look like a brand-name clash."""
    stem = re.sub(r"[^a-z0-9]", "", domain.split(".")[0].lower())
    product_text = " ".join(niche.get("product_phrases") or []).lower()
    words = {w for w in (niche.get("brand_words") or []) if len(w) >= BRAND_MIN and w.rstrip("s") not in product_text}
    words = {w[:-1] if w.endswith("s") and len(w) > BRAND_MIN else w for w in words}
    if len(stem) >= BRAND_MIN:
        words.add(stem)
    return words


def is_brand_search(keyword: str, brands: set[str]) -> bool:
    k = re.sub(r"[^a-z0-9 ]", "", keyword.lower())
    joined = k.replace(" ", "")
    return any(b in joined for b in brands)


def market_keywords(niche: dict, my_rankings: dict[str, dict], site_kws: list[dict], brands: set[str], limit: int = 60) -> list[str]:
    """The searches that make up your market: what you sell, plus the non-brand searches you already show up for."""
    out = list(niche.get("product_phrases") or [])
    own = sorted(({"keyword": k, **v} for k, v in my_rankings.items()), key=lambda r: -(r.get("volume") or 0))
    for row in own + sorted(site_kws, key=lambda r: -(r.get("volume") or 0)):
        k = row.get("keyword") or ""
        if k and (row.get("volume") or 0) >= 10 and not is_brand_search(k, brands) and " " in k:
            out.append(k)
    seen, kws = set(), []
    for k in out:
        k = k.lower().strip()
        if k and k not in seen and not is_brand_search(k, brands):
            seen.add(k)
            kws.append(k)
    return kws[:limit]


def _size_fit(theirs: int | None, yours: int | None) -> float:
    """1.0 for a rival in your league or a few steps ahead, falling to 0 two orders of magnitude outside it.

    The league runs from a tenth of your visits (at least 300 a month: a site with 5 visits teaches you little)
    up to 100 times your visits (at least 100,000: niche leaders like oneractive.com are worth learning from
    even for a brand-new shop). Giants past that are set aside before scoring."""
    if theirs is None:
        return 0.5
    low = max((yours or 0) / 10, 300)
    high = max((yours or 0) * 100, 100_000)
    t = max(theirs, 1)
    gap = math.log10(low / t) if t < low else (math.log10(t / high) if t > high else 0.0)
    return round(max(0.0, 1 - gap / 2), 3)


def _focus(shared: int, their_keywords: int | None) -> float:
    """How much of a site is about your market: shared searches as a share of all its searches, on a log scale.
    A specialist like oneractive.com (7 of 4,554) scores 0.7; hm.com (8 of 391,594) scores 0.1."""
    if not shared or not their_keywords:
        return 0.3
    ratio = shared / max(their_keywords, shared)
    return round(min(1.0, max(0.0, (math.log10(ratio) + 5) / 3.2)), 3)


def gather(domain: str, niche: dict, manual: list[dict] | None = None, max_searches: int = 2,
           my_rankings: dict[str, dict] | None = None, my_traffic: int | None = None,
           blocked: list[str] | None = None, auto: bool = True) -> dict:
    """Collect candidates from every source and score them.

    Returns {"candidates", "serps", "excluded", "errors", "market_keywords"}. The SERPs are returned too: the
    AI-visibility check reuses their AI Overviews instead of paying twice. With auto=False only the owner's
    list is used (they confirmed it), plus the live searches the AI check needs."""
    cands: dict[str, dict] = {}
    excluded_list: list[dict] = []
    errors: list[str] = []
    my_rankings = my_rankings or {}
    blocked_set = {b.lower() for b in blocked or []}
    brands = _brand_stems(domain, niche)

    def exclude(d: str, reason: str, **extra) -> None:
        if not any(e["domain"] == d for e in excluded_list):
            excluded_list.append({"domain": d, "reason": reason, **extra})

    def cand(d: str) -> dict:
        return cands.setdefault(d, {"domain": d, "found_by": [], "serp_hits": [], "shared_keywords": 0})

    def allowed(d: str) -> bool:
        if d in cands and "manual" in cands[d]["found_by"]:
            return True
        if d in blocked_set:
            exclude(d, "you removed it")
            return False
        why_not = excluded(d, domain)
        if why_not:
            exclude(d, why_not)
            return False
        return True

    for i, m in enumerate(manual or []):
        c = cand(m["domain"])
        c.update({k: v for k, v in m.items() if v is not None})
        c["found_by"].append("manual")
        c["manual_order"] = i

    serps: list[dict] = []
    market: list[str] = []
    if dataforseo.enabled():
        site_kws: list[dict] = []
        if auto and len(my_rankings) < 15:
            # Little or no ranking data of your own: ask what Google thinks the site is about.
            try:
                site_kws = dataforseo.site_keywords(domain, limit=50)
            except dataforseo.BudgetExceeded:
                raise
            except Exception as exc:  # noqa: BLE001
                log.info("keywords_for_site failed: %s", exc)
        market = market_keywords(niche, my_rankings, site_kws, brands)

        if auto and market:
            try:
                for row in dataforseo.serp_competitors(market, limit=100):
                    if not allowed(row["domain"]):
                        continue
                    c = cand(row["domain"])
                    c["market_keywords"] = row["keywords_count"]
                    c["market_visibility"] = row["visibility"]
                    c["market_positions"] = dict(sorted(row["positions"].items(), key=lambda kv: kv[1] or 99)[:5])
                    c["found_by"].append("market")
            except dataforseo.BudgetExceeded:
                raise
            except Exception as exc:  # noqa: BLE001 - one source failing shouldn't stop discovery
                log.info("serp_competitors failed: %s", exc)
                errors.append(f"Market search data unavailable ({exc}).")

        if auto and my_rankings:
            try:
                for row in dataforseo.competitors(domain):
                    if not allowed(row["domain"]):
                        continue
                    c = cand(row["domain"])
                    for k, v in row.items():
                        if k == "shared_keywords" or c.get(k) is None:
                            c[k] = v
                    c["found_by"].append("search")
            except dataforseo.BudgetExceeded:
                raise
            except Exception as exc:  # noqa: BLE001
                log.info("competitors_domain failed: %s", exc)
                errors.append(f"Search-overlap data unavailable ({exc}).")

        # Live searches: the main product kinds, two-word ones first ("tanks" alone finds army tanks).
        phrases = niche.get("product_phrases") or niche.get("seed_searches") or []
        queries = sorted(phrases[:6], key=lambda q: " " not in q)[:max_searches]
        for q in queries:
            try:
                s = dataforseo.serp(q)
            except dataforseo.BudgetExceeded:
                raise
            except Exception as exc:  # noqa: BLE001
                log.info("SERP failed for %s: %s", q, exc)
                errors.append(f"Live Google results unavailable for '{q}' ({exc}).")
                continue
            serps.append(s)
            if not auto:
                continue
            for row in s["organic"]:
                if not row.get("rank") or row["rank"] > 20 or not allowed(row["domain"]):
                    continue
                c = cand(row["domain"])
                if not any(h["search"] == q for h in c["serp_hits"]):
                    c["serp_hits"].append({"search": q, "rank": row["rank"], "url": row.get("url")})
                if "serp" not in c["found_by"]:
                    c["found_by"].append("serp")

        # Size everyone we don't have numbers for, in one cheap call.
        unsized = [d for d, c in cands.items() if c.get("traffic") is None and "manual" not in c["found_by"]][:60]
        if unsized:
            try:
                for d, m in dataforseo.traffic_estimates(unsized).items():
                    if d in cands:
                        for k, v in m.items():
                            cands[d].setdefault(k, v)
            except dataforseo.BudgetExceeded:
                raise
            except Exception as exc:  # noqa: BLE001
                log.info("traffic estimates failed: %s", exc)

    out = []
    for c in cands.values():
        manual_c = "manual" in c["found_by"]
        traffic = c.get("traffic")
        if not manual_c:
            only_overlap = set(c["found_by"]) == {"search"}
            if only_overlap and is_brand_search(c["domain"].split(".")[0], brands):
                exclude(c["domain"], "only shares your brand name, not your products")
                continue
            if traffic and traffic >= GIANT_VISITS and traffic > GIANT_RATIO * max(my_traffic or 0, 100):
                exclude(c["domain"], f"much bigger all-round site (about {traffic:,} Google visits a month)", traffic=traffic)
                continue
        out.append(c)

    n_searches = max(len(serps), 1)
    max_shared = max([c.get("shared_keywords") or 0 for c in out] + [1])
    max_market = max([c.get("market_keywords") or 0 for c in out] + [1])
    for c in out:
        overlap = (c.get("shared_keywords") or 0) / max_shared
        coverage = (c.get("market_keywords") or 0) / max_market
        serp_share = len(c["serp_hits"]) / n_searches
        reach = min(1.0, 0.45 * coverage + 0.3 * overlap + 0.25 * serp_share + (0.15 if len(set(c["found_by"]) - {"manual"}) >= 2 else 0))
        shared_any = max(c.get("shared_keywords") or 0, c.get("market_keywords") or 0)
        c["focus"] = _focus(shared_any, c.get("keywords"))
        c["size_fit"] = _size_fit(c.get("traffic"), my_traffic)
        c["prescore"] = 1.0 if "manual" in c["found_by"] else round(0.55 * reach + 0.15 * c["focus"] + 0.30 * c["size_fit"], 3)
    out.sort(key=lambda c: (-(c["prescore"]), c.get("manual_order", 99)))
    return {"candidates": out, "serps": serps, "excluded": excluded_list, "errors": errors, "market_keywords": market}


def finalize(candidates: list[dict], your_niche: dict, n_searches: int, limit: int = 5, you_sell_online: bool = True) -> list[dict]:
    """Score candidates after their sites were read (each has "site" and "niche"), explain each, keep the best.

    When you run a shop, sites that sell nothing (blogs, clubs, guides) are pushed down. When you don't (a
    course or service site), that check is skipped: your rivals won't have product pages either."""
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
            if c["is_store"] is False and you_sell_online:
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
    if c.get("market_keywords"):
        best = next(iter(c.get("market_positions") or {}), None)
        extra = f", e.g. #{c['market_positions'][best]} for \"{best}\"" if best and c["market_positions"].get(best) else ""
        parts.append(f"ranks for {c['market_keywords']} of the searches for what you sell{extra}")
    if c.get("shared_keywords"):
        parts.append(f"ranks for {c['shared_keywords']:,} of the same Google searches as you")
    hits = c.get("serp_hits") or []
    if hits:
        best = min(hits, key=lambda h: h["rank"])
        parts.append(f"shows up in {len(hits)} of {n_searches} searches for your products (#{best['rank']} for \"{best['search']}\")")
    # Only words that name a kind of product you sell ("racket", "glove"), not brand names you both stock.
    kinds = {niche_mod._stem(w) for ph in your_niche.get("product_phrases") or [] for w in ph.split()}
    shared_terms = [t for t in (your_niche.get("terms") or [])
                    if t in set((c.get("niche") or {}).get("terms") or []) and (not kinds or t in kinds)]
    if shared_terms:
        parts.append("sells similar things (" + ", ".join(shared_terms[:3]) + ")")
    if c.get("traffic") is not None and "manual" not in c["found_by"]:
        parts.append(f"about {c['traffic']:,} Google visits a month")
    if not parts:
        return "Appears alongside you in Google."
    text = "; ".join(parts)
    return text[0].upper() + text[1:] + "."
