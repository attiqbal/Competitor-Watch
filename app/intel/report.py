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

from app import crawler, fetch
from app.intel import advice as advice_mod
from app.intel import opportunities
from app.intel import dataforseo, discovery, evidence, niche as niche_mod, pricing, questions as questions_mod, visibility

log = logging.getLogger(__name__)

MAX_AUTO_COMPETITORS = 5
MAX_TOTAL_COMPETITORS = 6
CANDIDATES_TO_READ = 8
REPORT_AI_QUESTIONS = 3  # each costs about $0.07 across ChatGPT, Gemini and Google; weekly tracking asks more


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


def run(url: str, manual_competitors: list[str] | None = None, progress: Callable[[str], None] | None = None,
        removed: list[str] | None = None, confirmed: bool = False) -> dict:
    """removed: competitors the owner took off the list (never suggested again).
    confirmed: the owner confirmed the list, so use exactly manual_competitors and skip automatic discovery."""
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
        return _run(report, url, domain, manual_competitors or [], step, search, removed or [], confirmed)
    except dataforseo.BudgetExceeded as exc:
        notes.append(str(exc))
        report.setdefault("you", {"domain": domain})
        report.setdefault("competitors", [])
        ev = evidence.build(report)
        report["evidence"] = ev.items
        report["advice"] = advice_mod.generate(report, ev)
        return report


def _run(report: dict, url: str, domain: str, manual_urls: list[str], step, search: bool,
         removed: list[str] | None = None, confirmed: bool = False) -> dict:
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
    found = discovery.gather(domain, niche, manual, my_rankings=my_rankings, my_traffic=me.get("traffic"),
                             blocked=removed, auto=not confirmed)
    notes += found["errors"]
    report["market_keywords"] = found["market_keywords"][:20]
    report["removed_competitors"] = sorted({r for r in removed or [] if r})
    report["confirmed_competitors"] = confirmed
    manual_c = [c for c in found["candidates"] if "manual" in c["found_by"]]
    auto_c = [c for c in found["candidates"] if "manual" not in c["found_by"]][:CANDIDATES_TO_READ]
    to_read = manual_c + auto_c

    step(f"Reading {len(to_read)} competitor sites")
    with ThreadPoolExecutor(max_workers=4) as pool:
        profiles = list(pool.map(fetch.in_context(lambda c: _profile(c.get("url") or f"https://{c['domain']}", limit=8)), to_read))
    for c, prof in zip(to_read, profiles):
        c["url"] = c.get("url") or f"https://{c['domain']}"
        c["site"] = prof
        c["niche"] = niche_mod.detect(prof, c["domain"]) if not prof.get("error") else {}
    sells_online = bool(my_site.get("product_count") or my_site.get("products_with_price_data"))
    finalists = discovery.finalize(manual_c, niche, len(found["serps"]), limit=MAX_TOTAL_COMPETITORS, you_sell_online=sells_online)
    finalists += discovery.finalize(auto_c, niche, len(found["serps"]), limit=MAX_AUTO_COMPETITORS, you_sell_online=sells_online)
    competitors = finalists[:MAX_TOTAL_COMPETITORS]
    picked = {c["domain"] for c in competitors}
    # Runners-up the owner can add with one click, best first: read but not picked, then not read.
    report["other_candidates"] = [
        {k: c.get(k) for k in ("domain", "traffic", "why_competitor", "relevance") if c.get(k) is not None}
        | {"why_competitor": c.get("why_competitor") or discovery.explain(c, niche, len(found["serps"]))}
        for c in found["candidates"] if c["domain"] not in picked and "manual" not in c["found_by"]
    ][:8]
    report["excluded_sites"] = found["excluded"][:12]

    # Words that say what you sell, and every site's own name, so missed searches stay on-topic and brand-free.
    my_brands = opportunities.own_brand_stems(domain, niche.get("brand_words") or [], my_site)
    all_brands = my_brands | {
        b for c in competitors
        for b in opportunities.brand_stems(c["domain"], [visibility.brand_name(c["domain"], (c.get("site") or {}).get("title"))])}
    vocab = opportunities.vocabulary(niche, my_site, list(my_rankings), my_brands)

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
        gap_rows: dict[str, list[dict]] = {}
        gaps = []
        for c in competitors[:3]:
            theirs = _soft(notes, f"Rankings for {c['domain']}", dataforseo.ranked_keywords, c["domain"], limit=100) or {}
            c["top_keywords"] = sorted(({"keyword": k, **v} for k, v in theirs.items()), key=lambda x: x.get("volume") or 0, reverse=True)[:10]
            gap_rows[c["domain"]] = _soft(notes, f"Keyword gap with {c['domain']}", dataforseo.keyword_gap, c["domain"], domain, default=[]) or []
        gaps, dropped = opportunities.clean_gaps(gap_rows, you=domain, my_rankings=my_rankings, vocab=vocab, brands=all_brands, own_brands=my_brands)
        gaps = rank_gaps(gaps, limit=None)
        report["keyword_gaps"] = gaps[:15]
        report["keyword_gaps_dropped"] = dropped

        step("Checking backlinks")
        for c in [me] + competitors:
            bl = _soft(notes if c is me else [], f"Backlinks for {c['domain']}", dataforseo.backlinks, c["domain"])
            if bl:
                c["backlinks"] = bl

    if search:  # all the cleaned gaps, not just the 15 shown, so close variants can be grouped
        report["opportunities"] = opportunities.build(
            domain=domain, my_rankings=my_rankings, gaps=gaps, own_brands=my_brands, site=my_site, vocab=vocab)

    # AI answers: the questions buyers would ask, written from what the site actually sells.
    shops = [{"domain": domain, "brand": visibility.brand_name(domain, my_site.get("title")), "is_you": True}] + [
        {"domain": c["domain"], "brand": visibility.brand_name(c["domain"], (c.get("site") or {}).get("title"))} for c in competitors
    ]
    qs = questions_mod.generate(my_site, domain, niche, search_keywords=search_kws, brand_name=shops[0]["brand"],
                                competitors=[s["brand"] for s in shops[1:]], limit=6)
    report["ai_questions"] = qs
    if search and qs:
        step("Asking AI assistants your buyers' questions")
        vis = _soft(notes, "AI-search visibility", visibility.check, shops, [q["text"] for q in qs], max_questions=REPORT_AI_QUESTIONS)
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
    report["crawl"] = crawl_summary(me, competitors)
    if report["crawl"]["via_dataforseo"]:
        notes.append(f"{report['crawl']['via_dataforseo']} page(s) were read through DataForSEO's crawler because the "
                     "store rate-limited ours (Shopify limits bots it doesn't recognise). They are marked in the report.")
    if report["crawl"]["refused"]:
        notes.append(f"{report['crawl']['refused']} page(s) couldn't be read at all: the store kept refusing our crawler "
                     "and no fallback was available. They are left out of the scores and price comparisons.")
    if report.get("ai_visibility"):
        report["ai_visibility"]["advice"] = visibility.how_to_get_mentioned(report["ai_visibility"], visibility.aeo_blockers(me.get("seo_audit")))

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


def rank_gaps(gaps: list[dict], limit: int | None = 15) -> list[dict]:
    """Order missed searches by opportunity: volume, how easy it is, how buyer-like the intent is and how
    on-topic it is. The score is scaled 0-100 against the best one, which is how the report labels it."""
    intent_weight = {"transactional": 1.3, "commercial": 1.2, "navigational": 0.3, "informational": 0.8}
    for g in gaps:
        diff = g.get("difficulty")
        ease = 1 - (diff / 100) * 0.7 if isinstance(diff, (int, float)) else 0.75
        best = min((c["rank"] for c in g["competitors"] if c.get("rank")), default=20)
        g["competitors"].sort(key=lambda c: c.get("rank") or 99)
        g["_raw"] = ((g.get("volume") or 0) * ease * intent_weight.get(g.get("intent") or "", 1.0)
                     * (1.2 if best <= 3 else 1.0) * (g.get("relevance") or 1.0))
    top = max((g["_raw"] for g in gaps), default=0)
    for g in gaps:
        g["opportunity"] = int(round(100 * g.pop("_raw") / top)) if top else 0
    return sorted(gaps, key=lambda g: -g["opportunity"])[:limit]


def crawl_summary(me: dict, competitors: list[dict]) -> dict:
    """How each site's pages were read: by us, through DataForSEO (store refused us), or not at all."""
    sites = []
    for c in [me] + competitors:
        site = c.get("site") or {}
        audit = c.get("seo_audit") or {}
        via = (site.get("products_via_dataforseo") or 0) + len(audit.get("borrowed_pages") or [])
        refused = (site.get("products_refused") or 0) + len(audit.get("unchecked_pages") or [])
        sites.append({"domain": c.get("domain"), "via_dataforseo": via, "refused": refused})
    return {"sites": sites, "via_dataforseo": sum(s["via_dataforseo"] for s in sites),
            "refused": sum(s["refused"] for s in sites)}


def _seo_scores(me: dict, competitors: list[dict]) -> None:
    """Run the SEO audit engine (app.seo.audit_site) on your site and each competitor.

    Stores a compact copy of the audit as c["seo_audit"], which the report page
    (app/report_view.py) shows as the SEO health score, category scores and fixes,
    and the plain number as c["seo_score"]."""
    try:
        from app.seo import audit as seo_audit
    except Exception:  # noqa: BLE001
        return
    rivals_rd = [(c.get("backlinks") or {}).get("referring_domains") for c in competitors]

    def one(c: dict) -> None:
        is_you = c is me
        try:
            # Your site: full crawl, speed test (PageSpeed, else local Lighthouse; the coverage says if neither ran),
            # backlinks compared with competitors. Competitors: the sample audit, to keep the report quick.
            res = seo_audit.audit_site(
                c.get("url") or f"https://{c['domain']}",
                with_vitals=is_you, check_links=is_you, check_bots=is_you, crawl=is_you,
                backlinks=c.get("backlinks"), competitor_refdomains=rivals_rd if is_you else None,
            )
        except Exception as exc:  # noqa: BLE001
            log.info("SEO audit failed for %s: %s", c["domain"], exc)
            return
        if not isinstance(res, dict) or not isinstance(res.get("score"), (int, float)):
            return
        if not any(200 <= (p.get("status") or 0) < 300 for p in res.get("pages") or []):
            log.info("SEO audit skipped for %s: no page could be read", c["domain"])
            return  # a site we couldn't open would get a misleading score
        c["seo_score"] = int(res["score"])
        keep = ("url", "rule_version", "score", "grade", "category_scores", "counts", "vitals", "rules_checked", "top_issues",
                "site_kind", "platform", "unchecked_pages", "partial", "missing_page_types", "borrowed_pages",
                "coverage", "score_complete", "pages_checked", "crawl", "site_checks", "lighthouse")
        compact = {k: res.get(k) for k in keep}
        compact["source"] = "full"
        compact["pages"] = [{"url": p.get("url"), "type": p.get("type"), "score": p.get("score")} for p in res.get("pages") or []]
        # Your own audit keeps every finding (the report lists fixes); competitors keep the top issues only.
        compact["findings"] = res.get("findings") if is_you else res.get("top_issues")
        a = res.get("aeo")
        if a:
            compact["aeo"] = a if is_you else {**a, "findings": [x for x in a["findings"] if x["severity"] in ("critical", "warning")][:5]}
            c["aeo_score"] = a["score"]
        c["seo_audit"] = compact

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(fetch.in_context(one), [me] + competitors))

