"""The "enter your website" analysis, start to finish.

1. Read your site and work out your niche.
2. Find competitors (search overlap + live Google results + any you typed in) and read their sites.
3. Compare search performance, keyword gaps, backlinks, prices and AI-search visibility.
4. Turn it all into numbered evidence, and write advice that cites it.

Every outside call is optional and fails soft: the report says what it couldn't check.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from app import crawler
from app.intel import advice as advice_mod
from app.intel import dataforseo, discovery, evidence, niche as niche_mod, pricing, visibility

log = logging.getLogger(__name__)

MAX_AUTO_COMPETITORS = 5
MAX_TOTAL_COMPETITORS = 6
CANDIDATES_TO_READ = 8


def _profile(url: str, limit: int = 12) -> dict:
    try:
        return crawler.site_profile(url, limit=limit)
    except Exception as exc:  # noqa: BLE001 - one bad site shouldn't sink the report
        log.info("Profile failed for %s: %s", url, exc)
        return {"url": url, "error": str(exc)}


def _soft(notes: list[str], what: str, fn, *args, default=None, **kwargs):
    """Run a data call; on failure add a plain note and return default. Budget stops propagate."""
    try:
        return fn(*args, **kwargs)
    except dataforseo.BudgetExceeded:
        raise
    except Exception as exc:  # noqa: BLE001
        log.info("%s failed: %s", what, exc)
        notes.append(f"{what} unavailable right now ({exc}).")
        return default


def run(url: str, manual_competitors: list[str] | None = None, progress: Callable[[str], None] | None = None) -> dict:
    step = progress or (lambda _msg: None)
    domain = crawler.domain_of(url)
    mode = dataforseo.mode()
    search = mode != "off"
    report: dict = {"url": url, "domain": domain, "search_data": search, "data_mode": mode, "notes": []}
    notes = report["notes"]
    if mode == "demo":
        notes.append("Sample data: search and AI figures are recorded examples, not live numbers for this site.")
    if not search:
        notes.append("Search rankings are off (no DataForSEO key), so add competitors yourself.")

    try:
        return _run(report, url, domain, manual_competitors or [], step, search)
    except dataforseo.BudgetExceeded as exc:
        notes.append(str(exc))
        report.setdefault("you", {"domain": domain})
        report.setdefault("competitors", [])
        ev = evidence.build(report)
        report["evidence"] = ev.items
        report["advice"] = advice_mod.generate(report, ev)
        return report


def _run(report: dict, url: str, domain: str, manual_urls: list[str], step, search: bool) -> dict:
    notes = report["notes"]

    # 1. You
    step("Reading your site")
    my_site = _profile(url)
    my_rankings: dict[str, dict] = {}
    me: dict = {"domain": domain, "url": url, "site": my_site, "found_by": []}
    if search:
        my_rankings = _soft(notes, "Your Google rankings", dataforseo.ranked_keywords, domain, limit=300) or {}
        overview = _soft(notes, "Your search overview", dataforseo.overview, domain) or {}
        me.update(overview)
        me["ranks"] = {k: {"rank": v.get("rank"), "volume": v.get("volume")} for k, v in my_rankings.items()}
        me["top_keywords"] = sorted(({"keyword": k, **v} for k, v in my_rankings.items()), key=lambda x: x.get("volume") or 0, reverse=True)[:10]
    search_kws = sorted(({"keyword": k, **v} for k, v in my_rankings.items()), key=lambda x: x.get("volume") or 0, reverse=True)[:30]
    niche = niche_mod.detect(my_site, domain, search_kws)
    report["niche"] = niche

    # 2. Competitors
    step("Finding your competitors")
    manual = []
    for extra in manual_urls:
        try:
            extra_url = crawler.normalise_url(extra)
        except ValueError:
            notes.append(f"Skipped \"{extra}\": not a website address.")
            continue
        d = crawler.domain_of(extra_url)
        if d != domain and all(m["domain"] != d for m in manual):
            manual.append({"domain": d, "url": extra_url})
    found = discovery.gather(domain, niche, manual)
    notes += found["errors"]
    manual_c = [c for c in found["candidates"] if "manual" in c["found_by"]]
    auto_c = [c for c in found["candidates"] if "manual" not in c["found_by"]][:CANDIDATES_TO_READ]
    to_read = manual_c + auto_c

    step(f"Reading {len(to_read)} competitor sites")
    with ThreadPoolExecutor(max_workers=4) as pool:
        profiles = list(pool.map(lambda c: _profile(c.get("url") or f"https://{c['domain']}", limit=8), to_read))
    for c, prof in zip(to_read, profiles):
        c["url"] = c.get("url") or f"https://{c['domain']}"
        c["site"] = prof
        c["niche"] = niche_mod.detect(prof, c["domain"]) if not prof.get("error") else {}
    finalists = discovery.finalize(manual_c, niche, len(found["serps"]), limit=MAX_TOTAL_COMPETITORS)
    finalists += discovery.finalize(auto_c, niche, len(found["serps"]), limit=MAX_AUTO_COMPETITORS)
    competitors = finalists[:MAX_TOTAL_COMPETITORS]
    report["excluded_sites"] = found["excluded"][:10]

    # 3. Compare
    if search and competitors:
        step("Comparing search performance")
        missing = [c["domain"] for c in competitors if c.get("traffic") is None]
        if missing:
            est = _soft(notes, "Traffic estimates", dataforseo.traffic_estimates, missing, default={}) or {}
            for c in competitors:
                if c["domain"] in est:
                    for k, v in est[c["domain"]].items():
                        c.setdefault(k, v)

        step("Finding searches your competitors win")
        gaps: dict[str, dict] = {}
        for c in competitors[:3]:
            theirs = _soft(notes, f"Rankings for {c['domain']}", dataforseo.ranked_keywords, c["domain"], limit=100) or {}
            c["top_keywords"] = sorted(({"keyword": k, **v} for k, v in theirs.items()), key=lambda x: x.get("volume") or 0, reverse=True)[:10]
            for row in _soft(notes, f"Keyword gap with {c['domain']}", dataforseo.keyword_gap, c["domain"], domain, default=[]) or []:
                g = gaps.setdefault(row["keyword"], {
                    "keyword": row["keyword"], "volume": row.get("volume") or 0, "intent": row.get("intent"),
                    "difficulty": row.get("difficulty"), "your_rank": (my_rankings.get(row["keyword"]) or {}).get("rank"),
                    "competitors": [],
                })
                g["competitors"].append({"domain": c["domain"], "rank": row.get("rank")})
        report["keyword_gaps"] = rank_gaps(list(gaps.values()))

        step("Checking backlinks")
        for c in [me] + competitors:
            bl = _soft(notes if c is me else [], f"Backlinks for {c['domain']}", dataforseo.backlinks, c["domain"])
            if bl:
                c["backlinks"] = bl

    # AI answers
    if search:
        step("Checking what AI assistants recommend")
        shops = [{"domain": domain, "brand": visibility.brand_name(domain, my_site.get("title")), "is_you": True}] + [
            {"domain": c["domain"], "brand": visibility.brand_name(c["domain"], (c.get("site") or {}).get("title"))} for c in competitors
        ]
        vis = _soft(notes, "AI-search visibility", visibility.check, shops, niche, serps=found["serps"])
        if vis:
            report["ai_visibility"] = vis
            notes += vis.pop("errors", [])
            for c in [me] + competitors:
                row = next((r for r in vis["share"] if r["domain"] == c["domain"]), None)
                if row:
                    c["ai_visibility"] = {"mentions": row["mentions"], "prompts_total": row["answers"], "share_pct": row["share_pct"]}

    # Prices
    my_median = my_site.get("price_median")
    matches = []
    for c in competitors:
        s = c.get("site") or {}
        pos = pricing.position(my_median, s.get("price_median"))
        if pos and (my_site.get("currency") == s.get("currency") or not s.get("currency")):
            c["price_position"] = pos
        for m in pricing.match_products(my_site.get("sample_products") or [], s.get("sample_products") or [],
                                        set(niche.get("brand_words") or []), set((c.get("niche") or {}).get("brand_words") or [])):
            matches.append({**m, "competitor": c["domain"]})
    report["price_matches"] = sorted(matches, key=lambda m: abs(m["diff_pct"]), reverse=True)[:12]
    niche["price_band"] = niche_mod.price_band(my_median, [(c.get("site") or {}).get("price_median") for c in competitors])

    _seo_scores(me, competitors)

    for c in competitors:
        c.pop("niche", None)  # internal; keep the report small
        c.pop("prescore", None)
    report["you"] = me
    report["competitors"] = competitors

    # 4. Advice
    step("Writing your advice")
    ev = evidence.build(report)
    report["evidence"] = ev.items
    report["advice"] = advice_mod.generate(report, ev)
    for w in report["advice"].get("win_their_customers") or []:
        c = next((c for c in competitors if c["domain"] == w["competitor"]), None)
        if c is not None:
            c["strengths"] = w.get("strengths") or []
            c["weaknesses"] = w.get("weaknesses") or []
    return report


def rank_gaps(gaps: list[dict], limit: int = 15) -> list[dict]:
    """Order missed searches by opportunity: volume, how easy it is, and how buyer-like the intent is."""
    intent_weight = {"transactional": 1.3, "commercial": 1.2, "navigational": 0.3, "informational": 0.8}
    for g in gaps:
        diff = g.get("difficulty")
        ease = 1 - (diff / 100) * 0.7 if isinstance(diff, (int, float)) else 0.75
        best = min((c["rank"] for c in g["competitors"] if c.get("rank")), default=20)
        g["competitors"].sort(key=lambda c: c.get("rank") or 99)
        g["opportunity"] = int(round((g.get("volume") or 0) * ease * intent_weight.get(g.get("intent") or "", 1.0) * (1.2 if best <= 3 else 1.0)))
    return sorted(gaps, key=lambda g: -g["opportunity"])[:limit]


def _seo_scores(me: dict, competitors: list[dict]) -> None:
    """Per-site SEO audit score, when the SEO audit engine (app.seo.audit_site) is available."""
    try:
        from app import seo
    except Exception:  # noqa: BLE001
        return
    audit = getattr(seo, "audit_site", None)
    if audit is None:
        return

    def one(c: dict) -> None:
        try:
            res = audit(c.get("url") or f"https://{c['domain']}", with_vitals=False)
        except Exception as exc:  # noqa: BLE001
            log.info("SEO audit failed for %s: %s", c["domain"], exc)
            return
        score = res.get("score") if isinstance(res, dict) else getattr(res, "score", None)
        if isinstance(score, (int, float)):
            c["seo_score"] = int(score)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(one, [me] + competitors))
