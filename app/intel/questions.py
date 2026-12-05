"""The questions real buyers would type into ChatGPT, Gemini or Google, written from the site's own pages.

The old check asked "best online shops to buy {niche label}", and when the label was wrong ("practice",
"training") every answer was about something else. Here the questions come from what the site actually
offers: the product types in its product names (four "... Sports Bra" products -> "sports bras"), the
services listed in its headline ("IELTS, PTE, TOEFL and OET practice tests"), and the non-brand Google
searches it already ranks for. The market (UK by default) is written into the question, because Gemini
has no location setting and ChatGPT's is only a hint.

Questions never contain the site's own name: the point is to see whether AI recommends it unprompted.
With an Anthropic key, Claude may rewrite the set from the same facts; its output is checked (no own
brand, real questions, sensible length) and topped up from the rule-based set. Users can edit them.
"""

from __future__ import annotations

import logging
import re
from collections import Counter

from app import ai, config

log = logging.getLogger(__name__)

MARKETS = {2826: "the UK", 2840: "the US", 2036: "Australia", 2124: "Canada", 2372: "Ireland", 2554: "New Zealand"}
CURRENCY = {2826: "£", 2840: "$", 2036: "A$", 2124: "C$", 2372: "€", 2554: "NZ$"}

# Words in product names that say nothing about what the product is.
_NOISE = set("""
xs s m l xl xxl xxxl size sizes one pack set of the a an and with in for by new
black white grey gray navy blue red green pink purple yellow orange brown beige cream ivory khaki olive tan
charcoal burgundy maroon lilac lavender sage mint coral teal silver gold multi multicolour multicolor
""".split())
# Heads too vague to ask about on their own.
_VAGUE = {"item", "product", "bundle", "kit", "gift", "card", "voucher", "sample", "edition", "collection", "range", "style"}
_WORD = re.compile(r"[a-z0-9][a-z0-9'\-]*")
_ACRONYM_LIST = re.compile(
    r"^\s*((?:[A-Z][A-Za-z0-9+&]*,\s*)+[A-Z][A-Za-z0-9+&]*,?\s+(?:and|&|or)\s+[A-Z][A-Za-z0-9+&]*)\s+([a-z][a-z \-]{2,40}?)\s*$"
)


def market() -> str:
    return MARKETS.get(config.DATAFORSEO_LOCATION_CODE, "the UK")


def currency_symbol() -> str:
    return CURRENCY.get(config.DATAFORSEO_LOCATION_CODE, "£")


def plural(phrase: str) -> str:
    words = phrase.split()
    last = words[-1]
    if last.endswith(("s", "wear", "ware")) or last in {"equipment", "clothing", "jewellery", "jewelry", "furniture", "kit"}:
        return phrase
    if re.search(r"[^aeiou]y$", last):
        last = last[:-1] + "ies"
    elif last.endswith(("sh", "ch", "x", "z")):
        last += "es"
    else:
        last += "s"
    return " ".join(words[:-1] + [last])


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _clean_name(name: str, brand: set[str]) -> list[str]:
    """'Mitre Impel Evo Training Football, Size 4' -> ['mitre', 'impel', 'evo', 'training', 'football']."""
    base = re.split(r",|\s[-–|/]\s|\(|\[", name or "")[0]
    words = [w.strip("'-") for w in _WORD.findall(base.lower())]
    return [w for w in words if w and w not in _NOISE and w not in brand and not any(ch.isdigit() for ch in w)]


def _product_types(products: list[str], brand: set[str]) -> list[str]:
    """Most common kinds of product, as shoppers would say them: 'sports bras', 'footballs'."""
    heads: Counter = Counter()
    pairs: Counter = Counter()
    for name in products:
        words = _clean_name(name, brand)
        if not words or _singular(words[-1]) in _VAGUE:
            continue
        head = _singular(words[-1])
        heads[head] += 1
        if len(words) >= 2:
            pairs[f"{words[-2]} {head}"] += 1
    out: list[str] = []
    covered: set[str] = set()
    # A two-word type ("sports bra") when several products share it, else the single word ("football").
    for phrase, n in pairs.most_common():
        if n >= 2:
            out.append(plural(phrase))
            covered.add(phrase.split()[-1])
    for head, n in heads.most_common():
        if head in covered:
            continue
        if n >= 2 or not out:
            pair = next((p for p, c in pairs.items() if p.endswith(" " + head)), None) if n == 1 and len(products) == 1 else None
            out.append(plural(pair or head))
            covered.add(head)
    return out[:4]


def _headline_topics(site: dict) -> list[str]:
    """Services named in the headline: 'IELTS, PTE, TOEFL and OET practice tests' -> 'IELTS practice tests', ..."""
    out: list[str] = []
    for text in (site.get("h1"), site.get("meta_description"), site.get("title")):
        for part in re.split(r"[|:–—]|\.\s", text or ""):
            m = _ACRONYM_LIST.match(part.strip())
            if m:
                names = [n.strip() for n in re.split(r",|\band\b|&|\bor\b", m.group(1)) if n.strip()]
                out += [f"{n} {m.group(2).strip()}" for n in names]
        if out:
            break
    return out


def _search_topics(search_keywords: list[dict] | None, brand: set[str]) -> list[str]:
    """Non-brand searches the site already ranks for, best first (those are proven buyer language)."""
    out = []
    for kw in sorted(search_keywords or [], key=lambda k: -(k.get("volume") or 0)):
        text = (kw.get("keyword") or "").lower().strip()
        words = text.split()
        if not (2 <= len(words) <= 5) or (kw.get("volume") or 0) < 30:
            continue
        if any(w in brand or any(b and b in w for b in brand if len(b) >= 4) for w in words):
            continue
        if words[0] in {"how", "what", "why", "when", "who", "is", "are", "can", "does", "do"}:
            continue
        out.append(plural(text))
    return out[:3]


def site_kind(site: dict) -> str:
    """'shop' when we saw products or prices, else 'site' (a service, course or publisher)."""
    if site.get("sample_products") or site.get("product_count") or site.get("price_median"):
        return "shop"
    return "site"


def _nice_price(p: float | None) -> int | None:
    if not p or p <= 0:
        return None
    for step in (10, 15, 20, 25, 30, 40, 50, 60, 75, 100, 150, 200, 250, 300, 400, 500, 750, 1000):
        if p * 1.15 <= step:
            return step
    return None


def _brand_set(domain: str, niche: dict | None, brand_name: str | None) -> set[str]:
    """The site's own name: the domain stem, the brand as written squashed, and name words of 5+ letters
    that are part of the domain ('waves', 'studios'). Niche brand words are only trusted when they are part
    of the domain: titles like 'Mock Test Room: IELTS, PTE' would otherwise make 'ielts' a brand word."""
    stem = re.sub(r"[^a-z0-9]", "", domain.split(".")[0].lower())
    out = {stem, re.sub(r"[^a-z0-9]", "", (brand_name or "").lower())}
    for w in [*((niche or {}).get("brand_words") or []), *_WORD.findall((brand_name or "").lower())]:
        if len(w) >= 5 and w in stem and w not in _NOISE:
            out.add(w)
    return {b for b in out if len(b) >= 2}


def mentions_brand(text: str, brand: set[str]) -> bool:
    low = re.sub(r"[^a-z0-9 ]", "", (text or "").lower())
    squashed = low.replace(" ", "")
    return any(b in low.split() or (len(b) >= 6 and b in squashed) for b in brand)  # squashed: "Mock Test Room" -> mocktestroom


def topics(site: dict, domain: str, niche: dict | None = None, search_keywords: list[dict] | None = None,
           brand_name: str | None = None) -> list[str]:
    brand = _brand_set(domain, niche, brand_name)
    products = [p.get("name") for p in site.get("sample_products") or [] if p.get("name")]
    found = _headline_topics(site) + _product_types(products, brand) + _search_topics(search_keywords, brand)
    label = (niche or {}).get("label")
    if not found and label:
        found.append(plural(label))
    out: list[str] = []
    for t in found:
        t = t.strip()
        if t and t.lower() not in {o.lower() for o in out} and not mentions_brand(t, brand):
            out.append(t)
    return out[:5]


def generate(site: dict, domain: str, niche: dict | None = None, *, search_keywords: list[dict] | None = None,
             competitors: list[str] | None = None, brand_name: str | None = None, limit: int = 6) -> list[dict]:
    """Return [{"text", "intent", "topic"}], at most `limit`. Intent is one of
    best | where | brands | budget | alternative | audience | platform."""
    kind = site_kind(site)
    ts = topics(site, domain, niche, search_keywords, brand_name)
    if not ts:
        return []
    rules = _rule_questions(kind, ts, site, niche or {}, competitors or [], limit)
    brand = _brand_set(domain, niche, brand_name)
    if ai.enabled():
        written = _claude_questions(kind, ts, site, niche or {}, competitors or [], brand, limit)
        if written:
            seen = {q["text"].lower() for q in written}
            return (written + [q for q in rules if q["text"].lower() not in seen])[:limit]
    return rules


def _rule_questions(kind: str, ts: list[str], site: dict, niche: dict, competitors: list[str], limit: int) -> list[dict]:
    where = market()
    t1 = ts[0]
    t2 = ts[1] if len(ts) > 1 else None
    t3 = ts[2] if len(ts) > 2 else None
    qs: list[tuple[str, str, str]] = []
    rival = next((c for c in competitors if len(re.sub(r"[^a-z0-9]", "", c.lower())) >= 3), None)  # "hm" reads badly
    if kind == "shop":
        qs.append(("best", f"What are the best {t1} to buy in {where}?", t1))
        qs.append(("where", f"Where can I buy good {t1} online in {where}?", t1))
        if t2:
            qs.append(("best", f"What are the best {t2} to buy in {where}?", t2))
        qs.append(("brands", f"Which brands make the best {t1}?", t1))
        price = _nice_price(site.get("price_median"))
        if price:
            qs.append(("budget", f"What are good {t1} under {currency_symbol()}{price}?", t1))
        if rival:
            qs.append(("alternative", f"What are good alternatives to {rival} for {t1}?", t1))
        if niche.get("audience"):
            qs.append(("audience", f"Which {t1} would you recommend for {niche['audience'].split(',')[0]}?", t1))
        if t3:
            qs.append(("where", f"Where can I buy {t3} online in {where}?", t3))
    else:
        qs.append(("platform", f"What is the best website for {t1}?", t1))
        qs.append(("where", f"Where can I find good {t1} online?", t1))
        if t2:
            qs.append(("platform", f"What is the best website for {t2}?", t2))
        qs.append(("best", f"Which {t1} do people in {where} recommend?", t1))
        if rival:
            qs.append(("alternative", f"What are good alternatives to {rival} for {t1}?", t1))
        if t3:
            qs.append(("where", f"Where can I find good {t3} online?", t3))
    out, seen = [], set()
    for intent, text, topic in qs:
        if text.lower() not in seen:
            seen.add(text.lower())
            out.append({"text": text, "intent": intent, "topic": topic})
    return out[:limit]


SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["questions"],
    "properties": {
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["text", "intent"],
                "properties": {
                    "text": {"type": "string"},
                    "intent": {"type": "string", "enum": ["best", "where", "brands", "budget", "alternative", "audience", "platform"]},
                },
            },
        }
    },
}

SYSTEM = (
    "You write the questions a real buyer would type into ChatGPT or Google when looking for what a website offers. "
    "Use only the facts given. Never use the website's own name. Plain, natural wording, one question each, under 120 characters."
)


def _claude_questions(kind: str, ts: list[str], site: dict, niche: dict, competitors: list[str], brand: set[str], limit: int) -> list[dict]:
    products = [p.get("name") for p in site.get("sample_products") or [] if p.get("name")][:15]
    prompt = (
        f"Market: {market()}\nKind: {'online shop' if kind == 'shop' else 'service or information website'}\n"
        f"Headline: {site.get('h1') or ''}\nTitle: {site.get('title') or ''}\nDescription: {site.get('meta_description') or ''}\n"
        f"What it offers (our reading): {', '.join(ts)}\n"
        + (f"Products: {'; '.join(products)}\n" if products else "")
        + (f"Typical price: {currency_symbol()}{site['price_median']}\n" if site.get("price_median") else "")
        + (f"Known competitors (may be used in 'alternatives to' questions): {', '.join(competitors[:3])}\n" if competitors else "")
        + f"\nWrite {limit} different questions a buyer in {market()} would ask an AI assistant before buying, mixing: "
          "best/recommendations, where to buy, brands, budget, alternatives to a competitor, needs of a specific buyer."
    )
    try:
        raw = ai._ask(prompt, SCHEMA, system=SYSTEM, effort="low")
    except Exception as exc:  # noqa: BLE001
        log.info("Claude questions failed: %s", exc)
        return []
    out = []
    for q in raw.get("questions") or []:
        text = " ".join((q.get("text") or "").split())
        if not (15 <= len(text) <= 160) or not text.endswith("?") or mentions_brand(text, brand):
            continue
        out.append({"text": text, "intent": q.get("intent") or "best", "topic": None, "by": "ai"})
    return out[:limit]


def clean_user_questions(lines: list[str] | str, limit: int) -> list[str]:
    """Questions typed by the user: one per line, trimmed, de-duplicated, max 200 characters each."""
    if isinstance(lines, str):
        lines = lines.splitlines()
    out, seen = [], set()
    for line in lines:
        text = " ".join(line.strip().lstrip("-*•0123456789.) ").split())[:200]
        if len(text) >= 5 and text.lower() not in seen:
            seen.add(text.lower())
            out.append(text)
    return out[:limit]
