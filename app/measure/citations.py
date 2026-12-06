"""Citation rate over time: of the answers each AI engine gave to your buyer questions, how many linked to your
site (cited) and how many named you (mentioned), week by week.

Built from the stored AI-answer runs (app/intel/ai_watch.py), so it covers every run already saved, not only new
ones. "Cited" means a link to your domain in the answer's sources; "named" means your brand or domain in the text.
These are the shopper questions you chose, asked once per run: a sample, not every question people ask.
"""

from __future__ import annotations

from app.intel import store, visibility


def _you(result: dict) -> str | None:
    return next((s["domain"] for s in result.get("share") or [] if s.get("is_you")), None)


def run_rates(result: dict) -> dict:
    """One run -> {"overall": {...}, "by_engine": {engine: {...}}} with answers, cited, named and their percentages."""
    domain = _you(result)
    engines: dict[str, dict] = {}
    for p in result.get("prompts") or []:
        for engine, r in (p.get("results") or {}).items():
            if not r or not r.get("shown"):
                continue
            e = engines.setdefault(engine, {"answers": 0, "cited": 0, "named": 0})
            e["answers"] += 1
            if domain and domain in (r.get("cited") or []):
                e["cited"] += 1
            if domain and domain in (r.get("mentioned") or []):
                e["named"] += 1

    def pct(d: dict) -> dict:
        n = d["answers"]
        return {**d, "cited_pct": round(100 * d["cited"] / n) if n else 0, "named_pct": round(100 * d["named"] / n) if n else 0}

    total = {"answers": sum(e["answers"] for e in engines.values()), "cited": sum(e["cited"] for e in engines.values()),
             "named": sum(e["named"] for e in engines.values())}
    return {"overall": pct(total), "by_engine": {k: pct(v) for k, v in engines.items()}}


def trend(user_id: int, runs: int = 12) -> dict | None:
    """Oldest first, for a chart: [{"date", "overall": {...}, "by_engine": {...}}] plus the engines seen and the change
    in cited % between the last two runs."""
    rows = store.ai_runs(user_id, limit=runs)
    if not rows:
        return None
    points = []
    engines: list[str] = []
    for r in reversed(rows):
        rates = run_rates(r["result"])
        if not rates["overall"]["answers"]:
            continue
        for e in rates["by_engine"]:
            if e not in engines:
                engines.append(e)
        points.append({"date": r["run_at"][:10], **rates})
    if not points:
        return None
    last, before = points[-1], (points[-2] if len(points) > 1 else None)
    change = (last["overall"]["cited_pct"] - before["overall"]["cited_pct"]) if before else None
    return {
        "points": points,
        "engines": engines,
        "engine_labels": {e: visibility.ENGINE_LABELS.get(e, e) for e in engines},
        "latest": last,
        "cited_change": change,
    }
