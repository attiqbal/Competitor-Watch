"""Weekly digest content: what your competitors did, what mattered most, and what to do about it.

Each change has an id (C1, C2, ...). Claude, when available, explains the week and suggests moves,
citing change ids; the same checks as the report advice apply (cited ids must exist, numbers must come
from the cited changes, no outside sites). Otherwise plain rules write it.
"""

from __future__ import annotations

import logging
from collections import defaultdict

from app import ai, db
from app.diff import _money
from app.intel import pricing, tracking
from app.intel.evidence import Evidence, check_claim

log = logging.getLogger(__name__)

SYSTEM = (
    "You write the weekly competitor email for a small UK online shop owner. Plain British English, warm but brief. "
    "You get this week's detected changes, each with an id (C1, C2, ...). Rules: cite the change ids every sentence relies on; "
    "only use numbers that appear in those changes, written the same way; only name competitors that appear in the changes; "
    "don't guess motives as facts (say 'looks like' or 'probably'). Suggest moves the owner can make this week, specific and small."
)

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["intro", "intro_changes", "competitors", "actions"],
    "properties": {
        "intro": {"type": "string", "description": "Two sentences: the most important thing that happened this week."},
        "intro_changes": {"type": "array", "items": {"type": "string"}},
        "competitors": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "what_it_means", "what_to_do", "changes"],
                "properties": {
                    "name": {"type": "string"},
                    "what_it_means": {"type": "string", "description": "Plain-English read of this competitor's week, 1-3 sentences."},
                    "what_to_do": {"type": "string", "description": "One concrete suggestion, or 'Nothing needed this week.'"},
                    "changes": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "actions": {
            "type": "array",
            "description": "Up to 3 moves for the owner this week, most important first.",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title", "detail", "changes"],
                "properties": {"title": {"type": "string"}, "detail": {"type": "string"}, "changes": {"type": "array", "items": {"type": "string"}}},
            },
        },
    },
}


# ---------- your own context, from your latest report ----------

def your_context(user_id: int) -> dict:
    """Your products and Google rankings from your most recent finished report (if any)."""
    for row in db.list_reports(user_id):
        if row["status"] != "done":
            continue
        rep = db.get_report(row["token"]) or {}
        data = rep.get("data") or {}
        you = data.get("you") or {}
        return {
            "products": (you.get("site") or {}).get("sample_products") or [],
            "ranks": you.get("ranks") or {k["keyword"]: {"rank": k.get("rank"), "volume": k.get("volume")} for k in you.get("top_keywords") or []},
            "brand_words": set((data.get("niche") or {}).get("brand_words") or []),
        }
    return {"products": [], "ranks": {}, "brand_words": set()}


# ---------- building the digest ----------

def _row(ch) -> dict:
    d = dict(ch)
    d.setdefault("old", d.get("old_value"))
    d.setdefault("new", d.get("new_value"))
    return d


def build(user, competitors, changes) -> dict:
    """Content for one user's digest. `changes` are DB rows with competitor_name; returns the template context."""
    ctx = your_context(user["id"])
    items = []
    for n, ch in enumerate(changes, start=1):
        c = _row(ch)
        c["ref"] = f"C{n}"
        c["importance"] = tracking.importance(c)
        extra = []
        if c["kind"] in ("price_drop", "price_rise", "sale_started") and c.get("page_url"):
            note = tracking.price_context(c["competitor_id"], c["page_url"], _num(c.get("new"))) if c.get("competitor_id") else None
            if note:
                extra.append(note)
            yours = _your_match(c, ctx)
            if yours:
                extra.append(yours)
                c["importance"] = 3
        c["context"] = "; ".join(extra) or None
        items.append(c)

    by_comp: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for c in sorted(items, key=lambda c: -c["importance"]):
        by_comp[c["competitor_name"]][c["category"]].append(c)
    highlights = sorted((c for c in items if c["importance"] >= 3), key=lambda c: -c["importance"])[:5]
    quiet = [c["name"] for c in competitors if c["name"] not in by_comp]

    words = _ai_words(user, items) if ai.enabled() and items else None
    if words is None:
        words = _rule_words(items)
    return {
        "intro": words["intro"],
        "notes": words["notes"],
        "actions": words["actions"],
        "highlights": highlights,
        "by_comp": {k: dict(v) for k, v in by_comp.items()},
        "quiet": quiet,
        "stats": {"total": len(items), "important": sum(1 for c in items if c["importance"] >= 3), "competitors": len(competitors)},
        "method": words["method"],
    }


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _your_match(c: dict, ctx: dict) -> str | None:
    """'Similar to your X at £Y' when a competitor's price change hits a product you sell."""
    name = c["summary"].split(":")[0]
    theirs = [{"name": name, "price": _num(c.get("new")), "currency": None}]
    m = pricing.match_products(ctx["products"], theirs, ctx["brand_words"])
    if not m:
        return None
    m = m[0]
    return f"similar to your \"{m['your_product']}\" at {_money(m['your_price'], m.get('currency'))}"


def _line(c: dict) -> str:
    return c["summary"] + (f" ({c['context']})" if c.get("context") else "")


def _ai_words(user, items: list[dict]) -> dict | None:
    ev = Evidence()
    by_ref = {}
    for c in items:
        ev.items.append({"id": c["ref"], "text": f"{c['competitor_name']}: {_line(c)}", "source": "daily check"})
        by_ref[c["ref"]] = c
    prompt = (
        f"Shop: {user['store_name'] or 'a UK online shop'}.\n\nThis week's competitor changes:\n"
        + "\n".join(f"{c['ref']} [{c['competitor_name']}, {c['category']}, importance {c['importance']}/3]: {_line(c)}" for c in items)
        + "\n\nExplain the week and suggest the owner's moves. Cite change ids."
    )
    try:
        raw = ai._ask(prompt, SCHEMA, system=SYSTEM, effort="medium")
    except Exception as exc:  # noqa: BLE001
        log.exception("AI digest failed: %s", exc)
        return None
    known = {c["competitor_name"].lower() for c in items} | {(c.get("page_url") or "").split("/")[2].lower().removeprefix("www.") for c in items if (c.get("page_url") or "").startswith("http")}
    known.discard("")

    def ok(text, refs):
        problem = check_claim(text, refs, ev, known)
        if problem:
            log.info("Dropped digest text: %s", problem)
        return problem is None

    rules = _rule_words(items)
    intro = raw["intro"] if ok(raw["intro"], raw.get("intro_changes") or []) else rules["intro"]
    notes = {}
    for c in raw.get("competitors") or []:
        if c["name"] not in {i["competitor_name"] for i in items}:
            continue
        refs = c.get("changes") or []
        notes[c["name"]] = {
            "what_it_means": c["what_it_means"] if ok(c["what_it_means"], refs) else rules["notes"].get(c["name"], {}).get("what_it_means", ""),
            "what_to_do": c["what_to_do"] if ok(c["what_to_do"], refs) else "",
            "changes": refs,
        }
    for name, n in rules["notes"].items():
        notes.setdefault(name, n)
    actions = [a for a in raw.get("actions") or [] if ok(f"{a['title']} {a['detail']}", a.get("changes") or [])][:3] or rules["actions"]
    return {"intro": intro, "notes": notes, "actions": actions, "method": "ai"}


ACTION_RULES = {
    "price_drop": ("Check your price on {thing}", "{comp} cut a price this week: {line}. If it's a product you both sell, decide whether to match it or explain why yours is worth more."),
    "sale_started": ("Plan your answer to {comp}'s sale", "{line}. Sales usually run a week or two; consider a small offer of your own on the same kind of product, or push free delivery."),
    "promo_started": ("Respond to {comp}'s offer", "{line}. Make sure your own best offer is visible on your home page this week."),
    "keyword_new_top10": ("Defend your Google ranking", "{line}. Refresh that page on your site: clearer title, better photos, an FAQ."),
    "keyword_up": ("Defend your Google ranking", "{line}. Refresh that page on your site: clearer title, better photos, an FAQ."),
    "new_product": ("Look at {comp}'s new products", "{line}. Check whether you have something similar, and whether your price and photos stand up."),
    "noindex_changed": ("Watch {comp}'s Google traffic", "{line}. If they've hidden pages from Google by mistake, it's a chance to pick up their searches."),
}


def _rule_words(items: list[dict]) -> dict:
    total = len(items)
    top = sorted(items, key=lambda c: -c["importance"])
    if not total:
        intro = "A quiet week: none of your competitors changed anything we track."
    else:
        lead = top[0]
        intro = f"We spotted {total} change{'s' if total != 1 else ''} across your competitors this week. The biggest: {lead['competitor_name']} — {_line(lead)}."
    notes = {}
    groups: dict[str, list] = defaultdict(list)
    for c in items:
        groups[c["competitor_name"]].append(c)
    for name, cs in groups.items():
        kinds = defaultdict(int)
        for c in cs:
            kinds[c["category"]] += 1
        parts = [f"{n} {cat} change{'s' if n != 1 else ''}" for cat, n in kinds.items()]
        notes[name] = {"what_it_means": f"{len(cs)} change{'s' if len(cs) != 1 else ''} this week: " + ", ".join(parts) + ".", "what_to_do": "", "changes": [c["ref"] for c in cs]}
    actions, seen = [], set()
    for c in top:
        rule = ACTION_RULES.get(c["kind"])
        if not rule or c["importance"] < 2 or (c["kind"], c["competitor_name"]) in seen:
            continue
        seen.add((c["kind"], c["competitor_name"]))
        thing = c["summary"].split(":")[0]
        actions.append({
            "title": rule[0].format(comp=c["competitor_name"], thing=thing),
            "detail": rule[1].format(comp=c["competitor_name"], line=_line(c)),
            "changes": [c["ref"]],
        })
        if len(actions) == 3:
            break
    return {"intro": intro, "notes": notes, "actions": actions, "method": "rules"}
