"""AI-search visibility: when shoppers ask ChatGPT, Gemini or Google (AI Overviews / AI Mode)
about your niche, which shops get named or cited — you, or your competitors?

A shop counts as "mentioned" when its brand name or domain appears in the answer text, and as
"cited" when the answer links to its site. Share of voice = that shop's mentions (named or cited,
counted once per answer) divided by all answers checked.
"""

from __future__ import annotations

import logging
import re

from app.intel import dataforseo

log = logging.getLogger(__name__)

ENGINE_LABELS = {
    "google_ai_overview": "Google AI Overviews",
    "google_ai_mode": "Google AI Mode",
    "chatgpt": "ChatGPT",
    "gemini": "Gemini",
}


def brand_name(domain: str, title: str | None = None) -> str:
    """The shop's name as people would write it: from the title when it matches the domain, else the domain."""
    stem = re.sub(r"[^a-z0-9]", "", domain.split(".")[0].lower())
    for part in re.split(r"\s[|–—:-]\s", title or ""):
        joined = re.sub(r"[^a-z0-9]", "", part.lower())
        if joined and len(joined) >= 3 and (joined == stem or joined in stem or stem in joined) and len(part) <= 40:
            return part.strip()
    return domain.split(".")[0]


def _mentions(text: str, domain: str, brand: str) -> bool:
    if not text:
        return False
    low = text.lower()
    if domain.lower() in low:
        return True
    # "Ember & Oak" in the text matches emberandoak.example: compare letters and digits only, & as "and".
    squashed = "".join(ch for ch in low.replace("&", "and") if ch.isalnum())
    stem = "".join(ch for ch in domain.split(".")[0].lower() if ch.isalnum())
    if len(stem) >= 8 and stem in squashed:  # short stems ("candles") would match ordinary words
        return True
    b = brand.lower().strip()
    if len(b) < 4 or (" " not in b and len(b) < 8):  # one short word ("candles") is too generic to count
        return False
    # Brand words separated by spaces, hyphens or nothing ("Acme Candles", "acme-candles", "AcmeCandles").
    pattern = r"\b" + r"[\s\-]?".join(re.escape(w) for w in b.split()) + r"\b"
    return re.search(pattern, low) is not None


def _score(answer: dict, shops: list[dict]) -> dict:
    cited_domains = {r["domain"] for r in answer.get("references") or []}
    mentioned, cited = [], []
    for s in shops:
        d = s["domain"]
        if any(cd == d or cd.endswith("." + d) for cd in cited_domains):
            cited.append(d)
        if _mentions(answer.get("text") or "", d, s.get("brand") or d):
            mentioned.append(d)
    other = sorted({d for d in cited_domains if not any(d == s["domain"] or d.endswith("." + s["domain"]) for s in shops)})
    return {"mentioned": mentioned, "cited": cited, "other_cited": other[:10]}


def check(shops: list[dict], niche: dict, serps: list[dict] | None = None, engines: list[str] | None = None, max_prompts: int = 3) -> dict:
    """shops: [{"domain", "brand", "is_you"}]. Returns the ai_visibility block of the report."""
    engines = engines or ["google_ai_overview", "chatgpt", "gemini"]
    results: list[dict] = []
    errors: list[str] = []
    used: list[str] = []

    if "google_ai_overview" in engines:
        serps = list(serps or [])
        if not serps and dataforseo.enabled():
            for q in (niche.get("seed_searches") or [])[:max_prompts]:
                try:
                    serps.append(dataforseo.serp(q))
                except dataforseo.BudgetExceeded:
                    raise
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"Google results unavailable for '{q}' ({exc}).")
        for s in serps:
            ov = s.get("ai_overview") or {}
            if not ov.get("present"):
                results.append({"prompt": s["keyword"], "engine": "google_ai_overview", "shown": False, "mentioned": [], "cited": [], "other_cited": []})
                continue
            results.append({"prompt": s["keyword"], "engine": "google_ai_overview", "shown": True, **_score(ov, shops)})
        if serps:
            used.append("google_ai_overview")

    if "google_ai_mode" in engines and dataforseo.enabled():
        for q in (niche.get("seed_searches") or [])[:max_prompts]:
            try:
                results.append({"prompt": q, "engine": "google_ai_mode", "shown": True, **_score(dataforseo.ai_mode(q), shops)})
            except dataforseo.BudgetExceeded:
                raise
            except Exception as exc:  # noqa: BLE001
                errors.append(f"Google AI Mode unavailable ({exc}).")
                break
        used.append("google_ai_mode")

    for engine in ("chatgpt", "gemini"):
        if engine not in engines or not dataforseo.enabled():
            continue
        ok = False
        for prompt in (niche.get("ai_prompts") or [])[:max_prompts]:
            try:
                ans = dataforseo.llm_answer(engine, prompt)
            except dataforseo.BudgetExceeded:
                raise
            except Exception as exc:  # noqa: BLE001
                log.info("%s failed: %s", engine, exc)
                errors.append(f"{ENGINE_LABELS[engine]} unavailable ({exc}).")
                break
            ok = True
            results.append({"prompt": prompt, "engine": engine, "shown": True, **_score(ans, shops)})
        if ok:
            used.append(engine)

    answers = [r for r in results if r.get("shown")]
    total = len(answers)
    share = []
    for s in shops:
        n = sum(1 for r in answers if s["domain"] in r["mentioned"] or s["domain"] in r["cited"])
        by_engine = {}
        for e in used:
            e_answers = [r for r in answers if r["engine"] == e]
            if e_answers:
                by_engine[e] = sum(1 for r in e_answers if s["domain"] in r["mentioned"] or s["domain"] in r["cited"])
        share.append({
            "domain": s["domain"],
            "is_you": bool(s.get("is_you")),
            "mentions": n,
            "answers": total,
            "share_pct": round(100 * n / total) if total else 0,
            "by_engine": by_engine,
        })
    share.sort(key=lambda x: (-x["mentions"], not x["is_you"]))

    # Prompts grouped for display: one row per question, one cell per engine.
    prompts: dict[str, dict] = {}
    for r in results:
        p = prompts.setdefault(r["prompt"], {"prompt": r["prompt"], "results": {}})
        p["results"][r["engine"]] = {k: r[k] for k in ("shown", "mentioned", "cited", "other_cited")}

    # Sites the AI keeps citing that aren't in your competitor list: often review sites or shops worth knowing.
    others: dict[str, int] = {}
    for r in answers:
        for d in r.get("other_cited") or []:
            others[d] = others.get(d, 0) + 1
    return {
        "engines": used,
        "engine_labels": {e: ENGINE_LABELS[e] for e in used},
        "answers_checked": total,
        "prompts": list(prompts.values()),
        "share": share,
        "often_cited_elsewhere": [{"domain": d, "answers": n} for d, n in sorted(others.items(), key=lambda x: -x[1])[:8]],
        "errors": errors,
    }
