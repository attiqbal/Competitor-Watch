"""Weekly AI-answer tracking: ask ChatGPT, Gemini and Google's AI Overviews each user's buyer questions,
store who was named or cited, and compare with last week for the dashboard and the digest email.

Questions start as the suggestions from the user's latest report (app/intel/questions.py) and can be
edited on the dashboard. Runs the night before the digest (jobs.weekly_refresh) on paid plans, and on
demand from the dashboard. Cost: about $0.07 per question across the three engines (ChatGPT ~$0.03,
Gemini ~$0.035, Google results ~$0.005; DataForSEO prices, Dec 2026), and DATAFORSEO_DAILY_BUDGET_USD
still caps total spend.
"""

from __future__ import annotations

import logging

from app import config, crawler, db, plans
from app.intel import dataforseo, questions as questions_mod, store, visibility

log = logging.getLogger(__name__)

QUESTIONS_BY_PLAN = {"free": 0, "starter": 5, "growth": 8, "agency": 12}


def question_limit(user) -> int:
    return QUESTIONS_BY_PLAN.get(plans.for_user(user).key, 0)


def engines() -> list[str]:
    raw = config.env("AI_WATCH_ENGINES", ",".join(visibility.DEFAULT_ENGINES))
    return [e.strip() for e in raw.split(",") if e.strip() in visibility.ENGINE_LABELS] or visibility.DEFAULT_ENGINES


def _latest_report(user_id: int) -> dict | None:
    for row in db.list_reports(user_id):
        if row["status"] == "done":
            rep = db.get_report(row["token"]) or {}
            if rep.get("data"):
                return rep["data"]
    return None


def _your_domain(user, data: dict | None) -> str | None:
    if user["store_url"]:
        return crawler.domain_of(user["store_url"])
    return (data or {}).get("domain")


def suggest(user, limit: int = 8) -> list[dict]:
    """Questions from the user's latest report: the ones it generated, or freshly generated from its data."""
    data = _latest_report(user["id"])
    if not data:
        return []
    domain = _your_domain(user, data) or data.get("domain")
    you = data.get("you") or {}
    site = you.get("site") or {}
    comps = [c["name"] for c in db.list_competitors(user["id"])] or [c["domain"] for c in data.get("competitors") or []]
    qs = questions_mod.generate(
        site, domain, data.get("niche") or {}, search_keywords=you.get("top_keywords"),
        competitors=[visibility.brand_name(c) for c in comps], brand_name=visibility.brand_name(domain, site.get("title")), limit=limit,
    )
    return qs or (data.get("ai_questions") or [])[:limit]


def questions_for(user, create: bool = True) -> list[dict]:
    saved = store.ai_questions(user["id"])
    if saved or not create:
        return saved
    fresh = suggest(user, limit=max(question_limit(user), 5))
    if fresh:
        store.set_ai_questions(user["id"], [{"text": q["text"], "intent": q.get("intent"), "source": "auto"} for q in fresh])
    return store.ai_questions(user["id"])


def save_user_questions(user, text: str) -> list[dict]:
    limit = max(question_limit(user), 3)
    cleaned = questions_mod.clean_user_questions(text, limit)
    old = {q["text"]: q for q in store.ai_questions(user["id"])}
    store.set_ai_questions(user["id"], [
        {"text": t, "intent": (old.get(t) or {}).get("intent"), "source": (old.get(t) or {}).get("source") or "user"} for t in cleaned
    ])
    return store.ai_questions(user["id"])


def reset_questions(user) -> list[dict]:
    store.set_ai_questions(user["id"], [])
    return questions_for(user)


def shops_for(user) -> list[dict]:
    data = _latest_report(user["id"])
    domain = _your_domain(user, data)
    if not domain:
        return []
    title = (((data or {}).get("you") or {}).get("site") or {}).get("title")
    shops = [{"domain": domain, "brand": visibility.brand_name(domain, title), "is_you": True}]
    titles = {c["domain"]: (c.get("site") or {}).get("title") for c in (data or {}).get("competitors") or []}
    for c in db.list_competitors(user["id"]):
        d = crawler.domain_of(c["url"])
        if d != domain and all(s["domain"] != d for s in shops):
            shops.append({"domain": d, "brand": visibility.brand_name(d, titles.get(d))})
    return shops


def run(user, limit: int | None = None) -> dict | None:
    """Ask this week's questions and store the result. None when there's nothing to ask or no search data."""
    if not dataforseo.enabled():
        return None
    limit = limit if limit is not None else question_limit(user)
    qs = [q["text"] for q in questions_for(user)][:limit]
    shops = shops_for(user)
    if not qs or not shops:
        return None
    result = visibility.check(shops, qs, engines=engines(), max_questions=limit)
    data = _latest_report(user["id"])
    result["advice"] = visibility.how_to_get_mentioned(result, visibility.aeo_blockers(((data or {}).get("you") or {}).get("seo_audit")))
    if result["answers_asked"]:
        store.add_ai_run(user["id"], result)
    return result


def summary(user, history: int = 8) -> dict | None:
    """This week vs last: share of voice per site with the change in points, your trend, questions won or lost."""
    runs = store.ai_runs(user["id"], limit=history)
    if not runs:
        return None
    latest, prev = runs[0]["result"], (runs[1]["result"] if len(runs) > 1 else None)
    before = {s["domain"]: s for s in (prev or {}).get("share") or []}
    share = []
    top = max([s["share_pct"] for s in latest.get("share") or []] or [0]) or 1
    for s in latest.get("share") or []:
        b = before.get(s["domain"])
        share.append({**s, "change": (s["share_pct"] - b["share_pct"]) if b else None, "bar": round(100 * s["share_pct"] / top)})
    you = next((s for s in share if s["is_you"]), None)

    def yours(res: dict) -> set[str]:
        d = you["domain"] if you else None
        return {p["prompt"] for p in res.get("prompts") or [] if d and any(
            d in (r.get("mentioned") or []) + (r.get("cited") or []) for r in (p.get("results") or {}).values())}

    won = sorted(yours(latest) - yours(prev)) if prev else []
    lost = sorted(yours(prev) - yours(latest)) if prev else []
    trend = [{"run_at": r["run_at"][:10], "share_pct": next((s["share_pct"] for s in r["result"].get("share") or [] if s.get("is_you")), 0)}
             for r in reversed(runs)]
    return {
        "run_at": runs[0]["run_at"],
        "engines": [visibility.ENGINE_LABELS.get(e, e) for e in latest.get("engines") or []],
        "answers": latest.get("answers_checked") or 0,
        "share": share,
        "you": you,
        "won": won,
        "lost": lost,
        "trend": trend,
        "has_previous": prev is not None,
        "prompts": latest.get("prompts") or [],
        "named_elsewhere": (latest.get("often_named_elsewhere") or [])[:6],
        "cited_elsewhere": (latest.get("often_cited_elsewhere") or [])[:6],
        "advice": (latest.get("advice") or [])[:3],
    }
