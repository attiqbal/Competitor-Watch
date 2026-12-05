"""AI-search visibility: when buyers ask ChatGPT, Gemini or Google (AI Overviews / AI Mode) the questions
they really ask (app/intel/questions.py), which brands and sites get named or cited: you, or your competitors?

Per answer we record:
- mentioned: your shop and listed competitors named in the answer text (brand name or domain);
- cited:     the same shops linked as a source;
- brands:    every brand the answer recommends, listed or not (bold names, list-item leads, cited sources);
- other_cited: every other site the answer links to (review sites, magazines, marketplaces, Reddit...);
- cited_pages: which of a shop's pages were cited, so you can see what page earns the mention.

Share of voice = answers that name or cite a shop / all answers checked (one count per answer).
how_to_get_mentioned() turns the same data into advice; every point names the answers it rests on.
"""

from __future__ import annotations

import logging
import re
from collections import Counter

from app.intel import dataforseo

log = logging.getLogger(__name__)

ENGINE_LABELS = {
    "google_ai_overview": "Google AI Overviews",
    "google_ai_mode": "Google AI Mode",
    "chatgpt": "ChatGPT",
    "gemini": "Gemini",
}
DEFAULT_ENGINES = ["chatgpt", "gemini", "google_ai_overview"]

# Sites whose role in AI answers is clear enough to advise on.
REVIEW_HINTS = ("review", "best", "guide", "magazine", "mag", "which.co.uk", "telegraph", "independent", "guardian", "vogue",
                "elle", "cosmopolitan", "glamour", "marieclaire", "goodhousekeeping", "womenshealth", "menshealth", "gq",
                "timeout", "standard.co.uk", "mumsnet", "wirecutter", "techradar", "forbes", "bbc.co.uk", "independent.co.uk")
COMMUNITY = ("reddit.com", "quora.com", "youtube.com", "tiktok.com", "instagram.com", "facebook.com", "mumsnet.com", "trustpilot.com")
MARKETPLACES = ("amazon.", "ebay.", "etsy.com", "notonthehighstreet.com", "johnlewis.com", "argos.co.uk", "asos.com", "zalando.")

_NOT_BRANDS = {
    "pros", "cons", "price", "prices", "why", "summary", "conclusion", "features", "key features", "best for", "note", "tip", "tips",
    "overview", "verdict", "quality", "comfort", "fit", "material", "materials", "support", "style", "sizing", "value", "budget",
    "durability", "design", "delivery", "returns", "shipping", "cost", "where to buy", "what to look for", "important", "options",
    "online", "in-store", "uk", "us", "pricing", "location", "website", "highlights", "considerations", "recommendation",
}


def _key(name: str) -> str:
    """Letters and digits only, & read as "and": 'Wick & Willow' and 'wickandwillow' compare equal."""
    return re.sub(r"[^a-z0-9]", "", (name or "").lower().replace("&", "and"))


def brand_name(domain: str, title: str | None = None) -> str:
    """The shop's name as people would write it: from the title when it matches the domain, else the domain."""
    stem = re.sub(r"[^a-z0-9]", "", domain.split(".")[0].lower())
    for part in re.split(r"\s[|–—:-]\s", title or ""):
        for joined in {_key(part), re.sub(r"[^a-z0-9]", "", part.lower())}:  # "H&M" is hm.com, "Wick & Willow" wickandwillow
            if joined and len(joined) >= 2 and (joined == stem or (len(joined) >= 3 and (joined in stem or stem in joined))) and len(part) <= 40:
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


def _matches(domain: str, shop_domain: str) -> bool:
    return domain == shop_domain or domain.endswith("." + shop_domain)


_BOLD = re.compile(r"\*\*([^*\n]{2,60})\*\*")
_LEAD = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s+(?:\*\*)?([A-Z0-9][^\n:–—]{1,50}?)(?:\*\*)?\s*(?:[:–—]|\s-\s)", re.M)
_HEADING = re.compile(r"^\s*#{2,4}\s+(?:\d+[.)]\s*)?([A-Z0-9][^\n]{1,50})$", re.M)


def _clean_brand(raw: str) -> str | None:
    name = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", raw).strip(" *_:.-–—()[]\"'")
    name = re.sub(r"\s*\(.*$", "", name).strip()
    if not name or len(name) > 40 or len(name.split()) > 5:
        return None
    if name.lower() in _NOT_BRANDS or name.lower().rstrip("s") in _NOT_BRANDS:
        return None
    if not (name[0].isupper() or name[0].isdigit()) or name.endswith("?"):
        return None
    if name.lower().startswith(("best ", "top ", "for ", "if ", "how ", "what ", "why ", "look ", "check ", "consider ")):
        return None
    return name


def named_brands(text: str, references: list[dict] | None = None) -> list[str]:
    """Brands an answer recommends: bold names, list-item leads and headings, plus cited sources the text names."""
    found: list[str] = []
    for rx in (_LEAD, _BOLD, _HEADING):
        for m in rx.finditer(text or ""):
            name = _clean_brand(m.group(1))
            if name:
                found.append(name)
    for ref in references or []:
        src = (ref.get("source") or "").strip()
        if src and _clean_brand(src) and _mentions(text, ref.get("domain") or "", src):
            found.append(src)
    out, seen = [], set()
    for n in found:
        key = _key(n)
        if key and key not in seen:
            seen.add(key)
            out.append(n)
    return out[:15]


def _score(answer: dict, shops: list[dict]) -> dict:
    refs = [r for r in answer.get("references") or [] if r.get("domain")]
    text = answer.get("text") or ""
    mentioned, cited, pages = [], [], {}
    for s in shops:
        d = s["domain"]
        hits = [r for r in refs if _matches(r["domain"], d)]
        if hits:
            cited.append(d)
            pages[d] = list(dict.fromkeys(r.get("url") for r in hits if r.get("url")))[:3]
        if _mentions(text, d, s.get("brand") or d):
            mentioned.append(d)
    other = sorted({r["domain"] for r in refs if not any(_matches(r["domain"], s["domain"]) for s in shops)})
    shop_keys = {_key(s.get("brand") or "") for s in shops} | {_key(s["domain"].split(".")[0]) for s in shops}
    brands = [b for b in named_brands(text, refs) if _key(b) not in shop_keys]
    return {"mentioned": mentioned, "cited": cited, "cited_pages": pages, "other_cited": other[:12], "brands": brands,
            "excerpt": text[:700]}


def _empty(prompt: str, engine: str, shown: bool = False) -> dict:
    return {"prompt": prompt, "engine": engine, "shown": shown, "mentioned": [], "cited": [], "cited_pages": {},
            "other_cited": [], "brands": [], "excerpt": ""}


def check(shops: list[dict], questions: list[str], engines: list[str] | None = None, max_questions: int = 6) -> dict:
    """shops: [{"domain", "brand", "is_you"}]; questions: what buyers ask. Returns the ai_visibility block."""
    engines = engines or DEFAULT_ENGINES
    qs = [q for q in questions if q][:max_questions]
    results: list[dict] = []
    errors: list[str] = []
    used: list[str] = []
    models: dict[str, str] = {}

    if "google_ai_overview" in engines and dataforseo.enabled():
        ok = False
        for q in qs:
            try:
                s = dataforseo.serp(q)
            except dataforseo.BudgetExceeded:
                raise
            except Exception as exc:  # noqa: BLE001
                errors.append(f"Google results unavailable for '{q}' ({exc}).")
                continue
            ok = True
            ov = s.get("ai_overview") or {}
            results.append({**_empty(q, "google_ai_overview", True), **_score(ov, shops)} if ov.get("present") else _empty(q, "google_ai_overview"))
        if ok:
            used.append("google_ai_overview")

    if "google_ai_mode" in engines and dataforseo.enabled():
        for q in qs:
            try:
                results.append({**_empty(q, "google_ai_mode", True), **_score(dataforseo.ai_mode(q), shops)})
            except dataforseo.BudgetExceeded:
                raise
            except Exception as exc:  # noqa: BLE001
                errors.append(f"Google AI Mode unavailable ({exc}).")
                break
        else:
            used.append("google_ai_mode")

    for engine in ("chatgpt", "gemini"):
        if engine not in engines or not dataforseo.enabled():
            continue
        ok = False
        for q in qs:
            try:
                ans = dataforseo.llm_answer(engine, q)
            except dataforseo.BudgetExceeded:
                raise
            except Exception as exc:  # noqa: BLE001
                log.info("%s failed: %s", engine, exc)
                errors.append(f"{ENGINE_LABELS[engine]} unavailable ({exc}).")
                break
            ok = True
            models[engine] = ans.get("model") or ""
            results.append({**_empty(q, engine, True), **_score(ans, shops), "fan_out": ans.get("fan_out") or []})
        if ok:
            used.append(engine)

    return summarise(shops, qs, results, used, errors, models)


def summarise(shops: list[dict], questions: list[str], results: list[dict], used: list[str], errors: list[str] | None = None,
              models: dict | None = None) -> dict:
    answers = [r for r in results if r.get("shown")]
    total = len(answers)
    share = []
    for s in shops:
        hit = [r for r in answers if s["domain"] in r["mentioned"] or s["domain"] in r["cited"]]
        by_engine = {}
        for e in used:
            e_answers = [r for r in answers if r["engine"] == e]
            if e_answers:
                by_engine[e] = sum(1 for r in e_answers if r in hit)
        share.append({
            "domain": s["domain"],
            "brand": s.get("brand"),
            "is_you": bool(s.get("is_you")),
            "mentions": len(hit),
            "named": sum(1 for r in answers if s["domain"] in r["mentioned"]),
            "cited": sum(1 for r in answers if s["domain"] in r["cited"]),
            "answers": total,
            "share_pct": round(100 * len(hit) / total) if total else 0,
            "by_engine": by_engine,
        })
    share.sort(key=lambda x: (-x["mentions"], not x["is_you"]))

    # One row per question, one cell per engine.
    prompts: dict[str, dict] = {q: {"prompt": q, "results": {}} for q in questions}
    for r in results:
        p = prompts.setdefault(r["prompt"], {"prompt": r["prompt"], "results": {}})
        p["results"][r["engine"]] = {k: r.get(k) for k in ("shown", "mentioned", "cited", "cited_pages", "other_cited", "brands", "excerpt", "fan_out")}

    # Sites and brands the AI keeps using that aren't in your competitor list.
    sites: Counter = Counter()
    brands: Counter = Counter()
    brand_label: dict[str, str] = {}
    for r in answers:
        sites.update(set(r.get("other_cited") or []))
        for b in r.get("brands") or []:
            key = _key(b)
            brands[key] += 1
            brand_label.setdefault(key, b)
    return {
        "engines": used,
        "engine_labels": {e: ENGINE_LABELS[e] for e in used},
        "models": models or {},
        "questions": list(questions),
        "answers_checked": total,
        "answers_asked": len(results),
        "prompts": [p for p in prompts.values() if p["results"]],
        "share": share,
        "often_cited_elsewhere": [{"domain": d, "answers": n} for d, n in sites.most_common(8)],
        "often_named_elsewhere": [{"brand": brand_label[k], "answers": n} for k, n in brands.most_common(10) if n >= 1][:8],
        "errors": errors or [],
    }


# ---------- advice ----------

def aeo_blockers(seo_audit: dict | None) -> list[str]:
    """Titles of critical AI-search readiness findings (things that stop AI crawlers reading the site)."""
    aeo = (seo_audit or {}).get("aeo") or {}
    return [f.get("title") for f in aeo.get("findings") or [] if f.get("severity") == "critical" and f.get("title")][:3]


def _kind(domain: str) -> str | None:
    if any(domain == c or domain.endswith("." + c) or domain.startswith(c) for c in COMMUNITY):
        return "community"
    if any(m in domain for m in MARKETPLACES):
        return "marketplace"
    if any(h in domain for h in REVIEW_HINTS):
        return "review"
    return None


def how_to_get_mentioned(vis: dict, aeo_blockers: list[str] | None = None) -> list[dict]:
    """Up to 5 concrete moves, each built only from what the answers showed: [{title, detail, why}]."""
    total = vis.get("answers_checked") or 0
    if not total:
        return []
    share = vis.get("share") or []
    you = next((s for s in share if s.get("is_you")), None)
    rivals = [s for s in share if not s.get("is_you") and s["mentions"]]
    prompts = vis.get("prompts") or []
    tips: list[dict] = []

    if aeo_blockers:
        tips.append({
            "title": "Let AI search tools read your site first",
            "detail": "Your site has issues that stop AI search crawlers reading or understanding it: " + "; ".join(aeo_blockers[:3]) + ". Fix these before anything else.",
            "why": "From your AI-search readiness check.",
        })

    review = [o for o in vis.get("often_cited_elsewhere") or [] if _kind(o["domain"]) == "review"][:3]
    if review:
        tips.append({
            "title": "Get into the articles AI quotes",
            "detail": "AI answers to your buyers' questions lean on " + ", ".join(f"{o['domain']} ({o['answers']} answer{'s' if o['answers'] != 1 else ''})" for o in review)
                      + ". Contact the writers of those round-ups with a product sample and a one-line reason you belong in them; AI tools repeat who these pages recommend.",
            "why": f"Cited in {sum(o['answers'] for o in review)} of {total} answers.",
        })

    comm = [o for o in vis.get("often_cited_elsewhere") or [] if _kind(o["domain"]) == "community"][:2]
    if comm:
        tips.append({
            "title": "Be part of the conversations AI reads",
            "detail": "Answers cited " + " and ".join(o["domain"] for o in comm)
                      + ". Take part honestly in threads about your products (as the owner, saying so), and ask happy customers to post reviews or videos.",
            "why": f"Community sites were cited in {sum(o['answers'] for o in comm)} answers.",
        })

    if rivals:
        top = rivals[0]
        pages = []
        for p in prompts:
            for r in (p.get("results") or {}).values():
                pages += (r.get("cited_pages") or {}).get(top["domain"], [])
        pages = list(dict.fromkeys(pages))[:2]
        mine = you["mentions"] if you else 0
        tips.append({
            "title": f"Study why AI picks {top.get('brand') or top['domain']}",
            "detail": f"{top.get('brand') or top['domain']} came up in {top['mentions']} of {total} answers, you in {mine}. "
                      + (f"The pages AI cited from them: {', '.join(pages)}. Make a better page for the same question on your site: specific facts, prices, sizes, materials, delivery and an FAQ." if pages
                         else "Look at how their home and category pages say what they sell and who for, and say it more clearly on yours."),
            "why": "From the answers checked this time.",
        })

    missed = []
    for p in prompts:
        res = [r for r in (p.get("results") or {}).values() if r.get("shown")]
        if res and you and not any(you["domain"] in (r.get("mentioned") or []) + (r.get("cited") or []) for r in res):
            missed.append(p["prompt"])
    if missed:
        tips.append({
            "title": "Answer your buyers' questions on your own pages",
            "detail": "You weren't named for: " + "; ".join(f'"{q}"' for q in missed[:3])
                      + ". Write a short guide or FAQ section that answers each one directly in the first two sentences, using the same words, and link it from your menu.",
            "why": f"Not named in any engine for {len(missed)} of {len(prompts)} questions.",
        })

    named = [b for b in vis.get("often_named_elsewhere") or [] if b["answers"] >= 2][:4]
    if named:
        tips.append({
            "title": "Know who AI recommends instead",
            "detail": "Brands AI named most often: " + ", ".join(f"{b['brand']} ({b['answers']})" for b in named)
                      + ". If any are real rivals, add them to your watched competitors so we track them every week.",
            "why": "Named across the answers checked.",
        })

    mk = [o for o in vis.get("often_cited_elsewhere") or [] if _kind(o["domain"]) == "marketplace"][:2]
    if mk and len(tips) < 5:
        tips.append({
            "title": "List where AI sends buyers",
            "detail": "Answers pointed buyers to " + " and ".join(o["domain"] for o in mk) + ". A listing there, with your brand name in the title, gives AI another place to find you.",
            "why": f"Cited in {sum(o['answers'] for o in mk)} answers.",
        })
    return tips[:5]
