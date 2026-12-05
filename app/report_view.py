"""Turns raw report data (built by app/analysis.py) into what the report page shows.

Every input field is optional: the analysis engine, the SEO audit engine and the
competitor engine can add or drop fields without breaking the page. Templates
only read the dict that `build()` returns.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

_STOP = {"your", "page", "pages", "with", "that", "this", "have", "from", "they", "make", "sure", "home", "product", "products", "google", "show", "shows"}

CURRENCY = {"GBP": "£", "USD": "$", "EUR": "€", "AUD": "A$", "CAD": "C$"}

# Columns of the comparison table. higher=None means "not better or worse", e.g. prices.
METRICS = [
    {"key": "traffic", "label": "Google visits / month", "short": "Visits", "help": "Estimated monthly visits from Google search.", "higher": True, "search": True},
    {"key": "keywords", "label": "Keywords", "short": "Keywords", "help": "Google searches the site shows up for.", "higher": True, "search": True},
    {"key": "top3", "label": "Top 3 rankings", "short": "Top 3", "help": "Searches where the site is in Google's top 3.", "higher": True, "search": True},
    {"key": "top10", "label": "Page-one rankings", "short": "Top 10", "help": "Searches where the site is on Google's first page.", "higher": True, "search": True},
    {"key": "ref_domains", "label": "Sites linking in", "short": "Links", "help": "Other websites that link to the site (referring domains). More links usually means higher rankings.", "higher": True, "search": True},
    {"key": "ai_share", "label": "AI answers share", "short": "AI share", "help": "How often AI assistants (ChatGPT, Gemini, Google AI) mention the site when shoppers ask for recommendations.", "higher": True, "search": False, "pct": True},
    {"key": "score", "label": "SEO health", "short": "SEO", "help": "Our 0-100 check of the home page and main pages.", "higher": True, "search": False},
    {"key": "aeo_score", "label": "AI-search readiness", "short": "AI-ready", "help": "Our 0-100 check of whether ChatGPT, Perplexity, Copilot and Google's AI answers can reach, understand and quote the site. A checklist, not a measure of how often AI cites it.", "higher": True, "search": False},
    {"key": "products", "label": "Products", "short": "Products", "help": "Products listed in the site's sitemap.", "higher": True, "search": False},
    {"key": "price_median", "label": "Typical price", "short": "Typical price", "help": "Middle price of a sample of products.", "higher": None, "search": False},
]


def _num(v: Any) -> float | None:
    try:
        return None if v is None or v == "" else float(v)
    except (TypeError, ValueError):
        return None


def grade_for(score: float | None) -> dict:
    if score is None:
        return {"grade": "–", "tone": "neutral", "label": "Not checked"}
    s = float(score)
    if s >= 85:
        return {"grade": "A", "tone": "good", "label": "Strong"}
    if s >= 70:
        return {"grade": "B", "tone": "good", "label": "Good"}
    if s >= 55:
        return {"grade": "C", "tone": "warn", "label": "Needs work"}
    if s >= 40:
        return {"grade": "D", "tone": "bad", "label": "Weak"}
    return {"grade": "F", "tone": "bad", "label": "Poor"}


# ---------- SEO score ----------

def _fallback_audit(site: dict, url: str) -> dict | None:
    """A small score from the crawler's site profile, used until the full audit engine provides one."""
    if not site or site.get("error"):
        return None
    title = site.get("title") or ""
    desc = site.get("meta_description") or ""
    checks = [
        {
            "id": "title", "category": "content", "impact": "high",
            "title": "Home page title",
            "status": "pass" if 30 <= len(title) <= 65 else ("fail" if not title else "warn"),
            "why": f"Your title is {len(title)} characters. Google shows about 60, and it's the biggest on-page signal." if title else "There is no title, so Google makes one up.",
            "how": "Put what you sell first, then your brand, in 30-65 characters.",
        },
        {
            "id": "meta_description", "category": "content", "impact": "medium",
            "title": "Search snippet (meta description)",
            "status": "pass" if 70 <= len(desc) <= 160 else ("fail" if not desc else "warn"),
            "why": "This is the text under your link in Google. A good one gets more clicks." if desc else "Without one, Google picks random text from the page and fewer people click.",
            "how": "Write 140-155 characters that say what you sell and why to buy from you.",
        },
        {
            "id": "h1", "category": "content", "impact": "medium",
            "title": "Main heading (H1)",
            "status": "pass" if site.get("h1") else "warn",
            "why": "The main heading tells Google and shoppers what the page is about.",
            "how": "Use one clear heading near the top that names your main products.",
        },
        {
            "id": "indexable", "category": "technical", "impact": "high",
            "title": "Google is allowed to show the page",
            "status": "fail" if site.get("noindex") else "pass",
            "why": "The page tells Google not to list it, so it can't rank at all." if site.get("noindex") else "Google is allowed to list your home page.",
            "how": "Remove the 'noindex' tag (check your theme and any password page).",
        },
        {
            "id": "https", "category": "technical", "impact": "high",
            "title": "Secure address (https)",
            "status": "pass" if (site.get("url") or url or "").startswith("https") else "warn",
            "why": "Browsers warn shoppers on pages without https, and Google prefers secure sites.",
            "how": "Turn on SSL in your shop settings (Shopify does this for free).",
        },
    ]
    checked = site.get("products_checked") or 0
    if checked:
        with_price = site.get("products_with_price_data") or 0
        checks.append({
            "id": "product_schema", "category": "products", "impact": "high",
            "title": "Prices readable by Google",
            "status": "pass" if with_price == checked else ("warn" if with_price else "fail"),
            "why": f"{with_price} of {checked} product pages we checked publish price data Google can show in results.",
            "how": "Use a theme or app that outputs Product structured data with price and stock.",
        })
    weights = {"high": 3, "medium": 2, "low": 1}
    points = {"pass": 1.0, "warn": 0.5, "fail": 0.0}
    total = sum(weights[c["impact"]] for c in checks)
    score = round(100 * sum(weights[c["impact"]] * points[c["status"]] for c in checks) / total)
    return {"score": score, "checks": checks, "source": "basic"}


SEVERITY = {  # audit engine severity -> (status, impact)
    "critical": ("fail", "high"), "error": ("fail", "high"),
    "warning": ("warn", "medium"), "tip": ("warn", "low"), "info": ("pass", "low"),
}


def _normalise_check(c: dict) -> dict:
    sev = (c.get("severity") or "").lower()
    status = (c.get("status") or c.get("result") or "").lower()
    impact = (c.get("impact") or "").lower()
    if sev in SEVERITY:
        status, impact = status or SEVERITY[sev][0], impact or SEVERITY[sev][1]
    status = {"passed": "pass", "ok": "pass", "good": "pass", "warning": "warn", "error": "fail", "failed": "fail", "critical": "fail"}.get(status, status)
    if status not in ("pass", "warn", "fail"):
        status = "warn"
    return {
        "id": c.get("id") or c.get("rule") or c.get("key") or c.get("title"),
        "title": c.get("title") or c.get("name") or c.get("id") or "Check",
        "status": status,
        "category": c.get("category") or "general",
        "impact": impact or "medium",
        "why": c.get("why") or c.get("detail") or c.get("message") or c.get("description") or "",
        # fix_platform holds steps for the site's own platform (Shopify, WordPress) and is empty otherwise,
        # so a non-Shopify site never sees Shopify menus.
        "how": c.get("how") or c.get("fix_platform") or c.get("fix") or c.get("fix_shopify") or c.get("recommendation") or "",
        "url": c.get("url"),
        "page_type": c.get("page_type"),
        "pages_affected": c.get("pages_affected"),
        "examples": c.get("examples") or [],
        "site_wide": bool(c.get("site_wide")),
    }


def _normalise_audit(audit: dict | None) -> dict | None:
    if not audit:
        return None
    score = _num(audit.get("score"))
    raw = audit.get("checks") or audit.get("findings") or audit.get("issues") or []
    if audit.get("aeo"):
        raw = [c for c in raw if c.get("category") != "AI readiness"]  # shown in the AI-search section instead
    checks = [_normalise_check(c) for c in raw]
    order = {"fail": 0, "warn": 1, "pass": 2}
    impact = {"high": 0, "critical": 0, "medium": 1, "low": 2}
    checks.sort(key=lambda c: (order[c["status"]], impact.get(c["impact"], 1)))
    cats = [
        {"key": k.get("key") or k.get("name"), "name": k.get("name") or k.get("key"), "score": _num(k.get("score"))}
        for k in (audit.get("categories") or [])
    ]
    if not cats and isinstance(audit.get("category_scores"), dict):
        cats = [{"key": k, "name": k, "score": _num(v)} for k, v in audit["category_scores"].items()]
    if not cats and checks:
        by: dict[str, list[dict]] = {}
        for c in checks:
            by.setdefault(c["category"], []).append(c)
        pts = {"pass": 100, "warn": 50, "fail": 0}
        cats = [
            {"key": k, "name": k.replace("_", " ").capitalize(), "score": round(sum(pts[c["status"]] for c in v) / len(v))}
            for k, v in by.items()
        ]
    for k in cats:
        k.update(grade_for(k["score"]))
    g = grade_for(score)
    counts = {s: sum(1 for c in checks if c["status"] == s) for s in ("fail", "warn", "pass")}
    if isinstance(audit.get("counts"), dict) and "critical" in audit["counts"]:
        ac = audit["counts"]
        counts = {"fail": ac.get("critical", 0), "warn": ac.get("warning", 0) + ac.get("tip", 0), "pass": None}
    vitals = audit.get("vitals") or None
    return {
        "score": None if score is None else round(score),
        **g,
        "word": audit.get("grade") if isinstance(audit.get("grade"), str) and len(audit.get("grade", "")) > 2 else g["label"],
        "categories": cats,
        "checks": checks,
        "counts": counts,
        "vitals": vitals,
        "pages": [{"url": p.get("url"), "type": p.get("type"), "score": _num(p.get("score"))} for p in audit.get("pages") or []],
        "source": audit.get("source") or ("full" if audit.get("rule_version") else "basic"),
        "site_kind": audit.get("site_kind"),
        "unchecked": audit.get("unchecked_pages") or [],
        "borrowed": audit.get("borrowed_pages") or [],
        "partial": bool(audit.get("partial")),
        "missing_types": audit.get("missing_page_types") or [],
        "aeo": _normalise_aeo(audit.get("aeo")),
        # what the score covers: older audits have no coverage, so they're treated as incomplete, never as complete
        "coverage": audit.get("coverage"),
        "complete": bool(audit.get("score_complete")),
        "pages_checked": _num(audit.get("pages_checked")) or len(audit.get("pages") or []),
        "crawl": audit.get("crawl"),
        "lighthouse": audit.get("lighthouse"),
        "basis": audit.get("score_basis"),
    }


def _normalise_aeo(a: dict | None) -> dict | None:
    """AI-search readiness (app/seo/aeo.py): score, categories, fixes and the crawler table."""
    if not a or _num(a.get("score")) is None:
        return None
    score = round(_num(a["score"]))
    checks = [_normalise_check(c) for c in a.get("findings") or [] if c.get("severity") != "info"]
    order = {"fail": 0, "warn": 1, "pass": 2}
    checks.sort(key=lambda c: order[c["status"]])
    cats = []
    for k in (a.get("categories") or {}).values():
        cats.append({"name": k.get("label"), "score": _num(k.get("score")), **grade_for(_num(k.get("score")))})
    crawlers = a.get("crawlers") or []
    return {
        "score": score, **grade_for(score),
        "word": a.get("grade") or grade_for(score)["label"],
        "categories": cats,
        "checks": checks,
        "search_crawlers": [c for c in crawlers if c.get("kind") == "search"],
        "training_crawlers": [c for c in crawlers if c.get("kind") == "training"],
        "llms_txt": a.get("llms_txt"),
        "note": a.get("note") or "",
    }


def audit_for(row: dict) -> dict | None:
    site = row.get("site") or {}
    raw = row.get("seo_audit") or site.get("seo_audit") or _fallback_audit(site, row.get("url") or "")
    return _normalise_audit(raw)


# ---------- comparison ----------

def _row(entry: dict, is_you: bool) -> dict:
    site = entry.get("site") or {}
    audit = audit_for(entry)
    domain = entry.get("domain") or ""
    return {
        "domain": domain,
        "name": entry.get("name") or site.get("title") or domain,
        "url": entry.get("url") or site.get("url") or (f"https://{domain}" if domain else ""),
        "is_you": is_you,
        "error": bool(site.get("error")),
        "traffic": _num(entry.get("traffic")),
        "keywords": _num(entry.get("keywords")),
        "top3": _num(entry.get("top3")),
        "top10": _num(entry.get("top10")),
        "shared": _num(entry.get("shared_keywords")),
        "products": _num(site.get("product_count")) or None,
        "price_median": _num(site.get("price_median")),
        "price_low": _num(site.get("price_low")),
        "price_high": _num(site.get("price_high")),
        "currency": site.get("currency") or entry.get("currency"),
        "score": audit["score"] if audit else None,
        "aeo_score": audit["aeo"]["score"] if audit and audit.get("aeo") else None,
        "audit": audit,
        "ref_domains": _num((entry.get("backlinks") or {}).get("referring_domains")),
        "ai_share": _num((entry.get("ai_visibility") or {}).get("share_pct")),
        "relevance": _num(entry.get("relevance")),
        "found_by": entry.get("found_by") or [],
        "price_position": entry.get("price_position"),
        "why_competitor": entry.get("why_competitor") or entry.get("reason"),
        "strengths": entry.get("strengths") or [],
        "weaknesses": entry.get("weaknesses") or [],
        "audience": entry.get("audience"),
        "initial": (domain[:1] or "?").upper(),
    }


def _rank_column(rows: list[dict], key: str) -> None:
    vals = [r[key] for r in rows if r[key] is not None]
    top = max(vals) if vals else None
    for r in rows:
        v = r[key]
        r.setdefault("bars", {})[key] = round(100 * v / top) if (v is not None and top) else 0
        r.setdefault("rank", {})[key] = (1 + sum(1 for x in vals if x > v)) if v is not None else None
        r.setdefault("best", {})[key] = v is not None and v == top and len(vals) > 1


def _standing(metric: dict, rows: list[dict]) -> dict | None:
    key = metric["key"]
    you = rows[0]
    ranked = [r for r in rows if r[key] is not None]
    if you[key] is None or len(ranked) < 2:
        return None
    leader = max(ranked, key=lambda r: r[key])
    rank = you["rank"][key]
    if rank == 1:
        others = [r[key] for r in ranked if not r["is_you"]]
        runner = max(others) if others else 0
        note = "You lead." if not runner else f"You lead by {fmt_compact(you[key] - runner)}."
    else:
        note = f"{leader['domain']} has {fmt_compact(leader[key] - you[key])} more."
    return {
        "key": key, "label": metric["label"], "short": metric["short"], "rank": rank, "of": len(ranked),
        "you": you[key], "leader": leader["domain"], "leader_value": leader[key], "note": note,
        "tone": "good" if rank == 1 else ("warn" if rank <= (len(ranked) + 1) // 2 else "bad"),
        "is_score": key == "score",
    }


def fmt_compact(v: float | None) -> str:
    if v is None:
        return "–"
    v = float(v)
    if abs(v) >= 1_000_000:
        return f"{v / 1_000_000:.1f}".rstrip("0").rstrip(".") + "M"
    if abs(v) >= 10_000:
        return f"{v / 1000:.0f}k"
    if abs(v) >= 1000:
        return f"{v / 1000:.1f}".rstrip("0").rstrip(".") + "k"
    return f"{v:,.0f}"


def fmt_money(v: float | None, cur: str | None) -> str:
    if v is None:
        return "–"
    sym = CURRENCY.get(cur or "", "")
    return f"{sym}{v:,.0f}" if float(v).is_integer() or v >= 100 else f"{sym}{v:,.2f}"


def _price_position(you: dict, others: list[dict]) -> dict | None:
    mine = you["price_median"]
    theirs = [r["price_median"] for r in others if r["price_median"] is not None]
    if mine is None or not theirs:
        return None
    avg = round(sum(theirs) / len(theirs))
    diff = round(100 * (mine - avg) / avg) if avg else 0
    if diff <= -10:
        word, tone = "cheaper", "good"
    elif diff >= 10:
        word, tone = "pricier", "warn"
    else:
        word, tone = "about the same", "neutral"
    return {"diff": diff, "word": word, "tone": tone, "avg": avg, "you": mine, "currency": you["currency"]}


# ---------- advice ----------

def _improvements(advice: dict, audit: dict | None) -> list[dict]:
    items = []
    for i, imp in enumerate(advice.get("improvements") or []):
        items.append({
            "title": imp.get("title") or "",
            "why": imp.get("why") or "",
            "how": imp.get("how") or "",
            "impact": (imp.get("impact") or ("high" if i < 2 else "medium")).lower(),
            "effort": (imp.get("effort") or ("quick" if i % 2 == 0 else "medium")).lower(),
            "area": imp.get("area") or imp.get("category"),
            "evidence": imp.get("evidence") or [],
            "rule": None,
        })
    # Add serious SEO problems the advice didn't already cover (matched by shared words).
    def words(text: str) -> set[str]:
        return {w.rstrip("s") for w in re.findall(r"[a-z]{4,}", text.lower())} - _STOP
    covered = [words(i["title"] + " " + i["why"]) for i in items]
    for c in (audit or {}).get("checks", []):
        if len(items) >= 8:
            break
        if c["status"] == "pass" or (c["status"] == "warn" and c["impact"] == "low"):
            continue
        w = words(c["title"] + " " + c["why"])
        if any(len(w & seen) >= 3 for seen in covered):
            continue
        covered.append(w)
        items.append({
            "title": c["title"], "why": c["why"], "how": c["how"],
            "impact": "high" if c["impact"] in ("high", "critical") else "medium",
            "effort": "quick", "area": "SEO", "evidence": [], "rule": c["id"],
        })
    order = {"high": 0, "medium": 1, "low": 2}
    effort = {"quick": 0, "medium": 1, "big": 2}
    items.sort(key=lambda x: (order.get(x["impact"], 1), effort.get(x["effort"], 1)))
    return items


def _win(advice: dict, rows: list[dict]) -> list[dict]:
    by_domain = {r["domain"]: r for r in rows[1:]}
    grouped: dict[str, dict] = {}
    for w in advice.get("win_their_customers") or []:
        name = w.get("competitor") or ""
        key = next((d for d in by_domain if d and (d == name or d in name or name in d)), name)
        g = grouped.setdefault(key, {"competitor": key, "row": by_domain.get(key), "tactics": []})
        tactic = w.get("tactic")
        if tactic:
            g["tactics"].append({"text": tactic, "evidence": w.get("evidence") or []})
        for extra in ("strengths", "weaknesses"):
            if w.get(extra):
                g[extra] = w[extra]
    out = list(grouped.values())
    for g in out:
        row = g.get("row") or {}
        g.setdefault("strengths", row.get("strengths") or [])
        g.setdefault("weaknesses", row.get("weaknesses") or [])
    return out


def _ai(data: dict, rows: list[dict]) -> dict | None:
    ai = data.get("ai_visibility") or {}
    share = ai.get("share") or [
        {"domain": r["domain"], "share_pct": r["ai_share"]} for r in rows if r["ai_share"] is not None
    ]
    if not share:
        return None
    you = rows[0]["domain"]
    share = sorted(share, key=lambda s: -(_num(s.get("share_pct")) or 0))
    top = max((_num(s.get("share_pct")) or 0) for s in share) or 1
    for s in share:
        s["is_you"] = s.get("domain") == you
        s["bar"] = round(100 * (_num(s.get("share_pct")) or 0) / top)
    engines = {**{"chatgpt": "ChatGPT", "gemini": "Gemini", "google_ai_overview": "Google AI Overviews", "perplexity": "Perplexity", "claude": "Claude"}, **(ai.get("engine_labels") or {})}
    prompts = []
    for p in (ai.get("prompts") or [])[:8]:
        res = p.get("results") or {}
        prompts.append({
            "prompt": p.get("prompt"),
            "engines": [
                {"name": engines.get(e, e), "shown": v.get("shown", True),
                 "you": you in (v.get("mentioned") or []) or you in (v.get("cited") or []),
                 "mentioned": v.get("mentioned") or [], "brands": (v.get("brands") or [])[:4]}
                for e, v in res.items()
            ],
        })
    asked = {p["prompt"] for p in prompts}
    return {
        "share": share,
        "engines": [engines.get(e, e) for e in ai.get("engines") or []],
        "prompts": prompts,
        "answers_checked": ai.get("answers_checked"),
        "elsewhere": (ai.get("often_cited_elsewhere") or [])[:6],
        "named_elsewhere": (ai.get("often_named_elsewhere") or [])[:6],
        "advice": (ai.get("advice") or [])[:5],
        "more_questions": [q["text"] for q in data.get("ai_questions") or [] if q.get("text") not in asked],
        "you_share": next((_num(s.get("share_pct")) for s in share if s["is_you"]), 0) or 0,
    }


def _gaps(gaps: list[dict]) -> list[dict]:
    top = max([_num(g.get("volume")) or 0 for g in gaps] or [0])
    out = []
    for g in gaps:
        vol = _num(g.get("volume"))
        best = min((c.get("rank") or 99 for c in g.get("competitors") or []), default=None)
        out.append({
            "keyword": g.get("keyword"),
            "volume": vol,
            "bar": round(100 * (vol or 0) / top) if top else 0,
            "your_rank": g.get("your_rank"),
            "competitors": g.get("competitors") or [],
            "best_rank": best,
            "difficulty": g.get("difficulty"),
            "opportunity": _num(g.get("opportunity")),
            "intent": g.get("intent"),
        })
    return out


KIND_LABEL = {
    "striking": ("Nearly there", "You're already on Google for this. Improve the page that ranks."),
    "weak_rivals": ("Rivals are weak", "None of your checked competitors is on Google's first page for it."),
    "gap": ("Rivals win this", "A competitor is on page one and you don't rank."),
}


def _opportunities(data: dict) -> dict:
    """The report's lead section: best search opportunities, easiest first, with a rough visit gain each."""
    items = []
    for o in data.get("opportunities") or []:
        label, why = KIND_LABEL.get(o.get("kind"), (o.get("kind") or "", ""))
        items.append({**o, "label": label, "why": why, "page_path": _path(o.get("page"))})
    you = data.get("you") or {}
    return {
        "list": items,  # not "items": Jinja would find dict.items first
        # Headline gain counts only the searches you're close on; rival searches are much less certain.
        "quick_gain": sum(o.get("visits_gain") or 0 for o in items if o.get("kind") == "striking"),
        "quick": sum(1 for o in items if o.get("kind") == "striking"),
        # Why the list may be empty: the site ranks for nothing yet, or search data is off.
        "ranks_for": len(you.get("ranks") or {}),
        "checked": "opportunities" in data,
    }


def _path(url: str | None) -> str:
    if not url:
        return ""
    p = urlparse(url)
    return (p.path or "/") if p.netloc else url


# ---------- entry point ----------

def build(data: dict) -> dict:
    you_raw = dict(data.get("you") or {})
    you_raw.setdefault("domain", data.get("domain"))
    you_raw.setdefault("url", data.get("url"))
    rows = [_row(you_raw, True)] + [_row(c, False) for c in data.get("competitors") or []]
    search = bool(data.get("search_data")) and any(r["traffic"] is not None or r["keywords"] is not None for r in rows)
    metrics = [m for m in METRICS if (search or not m["search"])]
    metrics = [m for m in metrics if any(r[m["key"]] is not None for r in rows)]
    for m in metrics:
        _rank_column(rows, m["key"])
    standings = [s for m in metrics if m["higher"] and (s := _standing(m, rows))]
    you = rows[0]
    overall_rank = None
    if standings:
        # Overall position: sort everyone by their average rank across the measured columns.
        def avg_rank(r):
            ranks = [r["rank"][s["key"]] for s in standings if r["rank"].get(s["key"])]
            return sum(ranks) / len(ranks) if ranks else 99
        ordered = sorted(rows, key=avg_rank)
        overall_rank = {"rank": ordered.index(you) + 1, "of": len(rows), "leader": ordered[0]["domain"]}
    advice = data.get("advice") or {}
    audit = you["audit"]
    wins = sum(1 for s in standings if s["rank"] == 1)
    return {
        "domain": data.get("domain") or you["domain"],
        "url": data.get("url") or you["url"],
        "headline": advice.get("headline") or "",
        "summary": advice.get("site_summary") or "",
        "notes": data.get("notes") or [],
        "search": search,
        "rows": rows,
        "you": you,
        "competitors": rows[1:],
        "metrics": metrics,
        "standings": standings,
        "overall": overall_rank,
        "wins": wins,
        "audit": audit,
        "price": _price_position(you, rows[1:]),
        "improvements": _improvements(advice, audit),
        "win": _win(advice, rows),
        "gaps": _gaps(data.get("keyword_gaps") or []),
        "gaps_dropped": data.get("keyword_gaps_dropped") or {},
        "opps": _opportunities(data),
        "top_keywords": you_raw.get("top_keywords") or [],
        "sample": bool(data.get("sample")) or data.get("data_mode") == "demo",
        "data_mode": data.get("data_mode") or ("live" if search else "off"),
        "niche": data.get("niche") or {},
        "ai": _ai(data, rows),
        "price_matches": data.get("price_matches") or [],
        "evidence": data.get("evidence") or [],
        "excluded": data.get("excluded_sites") or [],
        "suggestions": [c for c in data.get("other_candidates") or [] if c.get("domain")],
        "removed": data.get("removed_competitors") or [],
        "confirmed": bool(data.get("confirmed_competitors")),
        "market_keywords": data.get("market_keywords") or [],
        "grounding": advice.get("grounding") or None,
    }
