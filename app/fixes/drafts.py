"""Write the new text for each fix: search titles, meta descriptions, collection intros, image alt text.

Two writers, same rules:
- AI (Claude) when ANTHROPIC_API_KEY is set: better wording, and alt text that describes what the
  image actually shows (Claude looks at the product image).
- Plain rules otherwise, or whenever an AI draft breaks a rule below.

Rules every draft must pass (checked in code, not just asked for in the prompt):
- lengths Google usually shows: search title fits in about 60 characters once the theme adds
  " – Shop name"; meta description 70-155 characters; alt text 125 characters or fewer
- only facts from the store's own data or the owner's own words ("store facts"): a draft that
  promises free delivery, returns, discounts or "best/cheapest" when neither source says so is
  thrown away and the plain-rules version is used
- British English, no keyword stuffing, no ALL CAPS
"""

from __future__ import annotations

import html
import json
import logging
import re
from typing import Any

from app import ai, config

log = logging.getLogger(__name__)

TITLE_MAX = 60
TITLE_MIN = 20
DESC_MIN, DESC_MAX = 70, 155
ALT_MAX = 125
INTRO_MIN_WORDS, INTRO_MAX_WORDS = 40, 150

# Claims a draft may only make if the store's data or the owner's facts already say so.
CLAIMS = {
    "delivery": r"\b(free|next[- ]day|same[- ]day|fast|express)\s+(delivery|shipping)\b|\bdelivery\b|\bshipping\b|\bdispatch",
    "returns": r"\breturns?\b|\brefund",
    "discount": r"%\s*off|\bsale\b|\bdiscount|\bdeal\b|\bcheap",
    "superlative": r"\b(best|cheapest|lowest price|number one|#1|top[- ]rated|award[- ]winning)\b",
    "guarantee": r"\bguarantee|\bwarranty",
}


# ---------------- small text helpers ----------------

def clean(text: str | None) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    return re.sub(r"\s+", " ", text).strip()


_DANGLING = re.compile(r"(?:[\s,;:–—|&-]+|\s+(?:for|and|with|the|of|in|to|a|an|by|from|or|on|at))+$", re.I)


def fit(text: str, limit: int) -> str:
    """Trim to `limit` characters at a word boundary, without a dangling separator or 'for', 'and'..."""
    text = clean(text)
    if len(text) <= limit:
        return text
    cut = text[: limit + 1].rsplit(" ", 1)[0]
    return _DANGLING.sub("", cut)


def first_sentence(text: str) -> str:
    """The first sentence, split on sentence ends only (not the dot in £2.95)."""
    return re.split(r"(?<=[.!?])\s+(?=[A-Z0-9£$€])", clean(text), maxsplit=1)[0] if text else ""


def sentences_fit(parts: list[str], limit: int) -> str:
    """Join whole sentences while they fit; trim the first one if even that is too long."""
    out = ""
    for p in (clean(x) for x in parts if x and clean(x)):
        p = p if p.endswith((".", "!", "?")) else p + "."
        trial = f"{out} {p}".strip()
        if len(trial) <= limit:
            out = trial
        elif not out:
            out = fit(p, limit)
    return out


def suffix_len(shop_name: str) -> int:
    """Most themes add ' – Shop name' to every page title unless it's already there."""
    return len(f" – {shop_name}") if shop_name else 0


def title_budget(shop_name: str) -> int:
    return max(30, TITLE_MAX - suffix_len(shop_name))


def effective_title(title: str, shop_name: str) -> str:
    if shop_name and shop_name.lower() not in title.lower():
        return f"{title} – {shop_name}"
    return title


def money(amount: Any, currency: str | None) -> str | None:
    try:
        value = float(amount)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    sym = {"GBP": "£", "EUR": "€", "USD": "$", "AUD": "A$", "CAD": "C$"}.get((currency or "").upper())
    text = f"{value:,.2f}".replace(".00", "")
    return f"{sym}{text}" if sym else f"{text} {currency or ''}".strip()


def unsupported_claims(draft: str, *sources: str) -> list[str]:
    """Claims in the draft that none of the sources make."""
    src = " ".join(s or "" for s in sources).lower()
    bad = []
    for name, pattern in CLAIMS.items():
        if re.search(pattern, draft, re.I) and not re.search(pattern, src, re.I):
            bad.append(name)
    return bad


def shouty(text: str) -> bool:
    words = re.findall(r"[A-Za-z]{4,}", text)
    return bool(words) and sum(w.isupper() for w in words) / len(words) > 0.5


def ok_title(t: str | None, budget: int) -> bool:
    return bool(t) and TITLE_MIN <= len(t) <= budget and not shouty(t)


def ok_desc(d: str | None) -> bool:
    return bool(d) and DESC_MIN <= len(d) <= DESC_MAX and not shouty(d)


def ok_alt(a: str | None) -> bool:
    return bool(a) and 3 <= len(a) <= ALT_MAX and not re.match(r"^(image|picture|photo) of\b", a, re.I)


# ---------------- plain-rules writers ----------------

def rule_title(item: dict, shop_name: str) -> str:
    """A search title from the real name, plus brand or type if there's room."""
    budget = title_budget(shop_name)
    name = clean(item["name"])
    if len(name) > budget:
        return fit(name, budget)
    for extra in (item.get("vendor"), item.get("type")):
        extra = clean(extra)
        if extra and extra.lower() not in name.lower() and extra.lower() != (shop_name or "").lower():
            candidate = f"{name} | {extra}" if item["kind"] != "collection" else f"{name} – {extra}"
            if len(candidate) <= budget:
                name = candidate
    if item["kind"] == "collection" and len(name) < TITLE_MIN:
        types, brands = _and((item.get("types") or [])[:3]), _and((item.get("brands") or [])[:2])
        candidates = [f"{name}: {types} from {brands}" if types and brands else "", f"{name}: {types}" if types else "",
                      f"{name} from {brands}" if brands else "", f"Shop {name} online"]
        for candidate in candidates:
            if TITLE_MIN <= len(candidate) <= budget:
                return candidate
    return name


def rule_description(item: dict, facts: str, shop_name: str = "") -> str:
    name = clean(item["name"])
    vendor = clean(item.get("vendor"))
    price = item.get("price_text")
    parts: list[str] = []
    if item["kind"] == "product":
        lead = f"{name} from {vendor}" if vendor and vendor.lower() not in name.lower() else name
        lead_sentence = first_sentence(item.get("description") or "")
        parts.append(f"Buy {lead}" + (f", from {price}" if price else ""))
        if lead_sentence and len(lead_sentence) < 120:
            parts.append(lead_sentence)
    elif item["kind"] == "collection":
        names = [clean(n) for n in item.get("product_names") or [] if clean(n)][:3]
        brands = item.get("brands") or []
        lead = f"Shop {name.lower() if name.isupper() else name}"
        if brands:
            lead += " from " + _and(brands[:3])
        parts.append(lead)
        if names:
            parts.append("Including " + _and(names))
    else:  # home
        parts.append(item.get("description") or name)
    if facts:
        parts.append(first_sentence(facts))
    out = sentences_fit(parts, DESC_MAX)
    if len(out) < DESC_MIN and item.get("description"):
        out = sentences_fit(parts + [clean(item["description"])], DESC_MAX)
    if len(out) < DESC_MIN and shop_name:
        out = sentences_fit(parts + [f"See the details and order online at {shop_name}"], DESC_MAX)
    return out


def rule_intro(item: dict, facts: str) -> str:
    """A short, factual collection intro as HTML. A starting point the owner should make their own."""
    name = clean(item["name"])
    names = [clean(n) for n in item.get("product_names") or [] if clean(n)][:4]
    brands = item.get("brands") or []
    types = item.get("types") or []
    count = item.get("count")
    s1 = f"Our {name.lower() if not name.isupper() else name} range"
    if types:
        s1 += " covers " + _and([t.lower() for t in types[:4]])
    if brands:
        s1 += (" from " if types else " brings together ") + _and(brands[:4])
    s1 += "."
    sents = [s1]
    if names:
        sents.append(f"Popular picks include {_and(names)}.")
    if count and count > len(names):
        sents.append(f"Browse all {count} products below and filter to find the right one for you.")
    if facts:
        sents.append(facts.strip().rstrip(".") + ".")
    return "<p>" + html.escape(" ".join(sents), quote=False) + "</p>"


def rule_alt(item: dict) -> str:
    name = clean(item["name"])
    pos = item.get("position") or 1
    return fit(name if pos == 1 else f"{name}, view {pos}", ALT_MAX)


def _and(items: list[str]) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


# ---------------- AI writers ----------------

SEO_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["items"],
    "properties": {"items": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["id", "title", "description"],
        "properties": {"id": {"type": "string"}, "title": {"type": "string"}, "description": {"type": "string"}},
    }}},
}

INTRO_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["items"],
    "properties": {"items": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["id", "intro"],
        "properties": {"id": {"type": "string"}, "intro": {"type": "string", "description": "Plain text, 2-4 short paragraphs separated by a blank line."}},
    }}},
}

ALT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["items"],
    "properties": {"items": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["id", "alt"],
        "properties": {"id": {"type": "string"}, "alt": {"type": "string"}},
    }}},
}

WRITER = (
    "You write search listings and product copy for a small online shop. Plain British English, written for shoppers. "
    "Use ONLY facts in the data you are given (product names, brands, types, prices, the existing description and the "
    "owner's store facts). Never add claims about delivery, returns, discounts, guarantees or being the best or cheapest "
    "unless the owner's store facts or the product data say so. No keyword stuffing, no ALL CAPS, no emoji."
)


def _seo_prompt(items: list[dict], shop_name: str, facts: str) -> str:
    return (
        f"Shop name: {shop_name}\nOwner's store facts: {facts or '(none given)'}\n\n"
        f"For each item write:\n"
        f"- title: the search result title, {TITLE_MIN}-{title_budget(shop_name)} characters. The shop's theme adds "
        f"' – {shop_name}' after it, so don't include the shop name. Most important words first: what it is, then brand or key detail.\n"
        f"- description: the meta description, {DESC_MIN}-{DESC_MAX} characters, one or two sentences that make a shopper "
        f"want to click: what it is, who it's for, a concrete detail (price or range) and, only if the store facts give one, a reason to buy here.\n\n"
        f"Items (JSON):\n{json.dumps(items, ensure_ascii=False, indent=1)}"
    )


def _ask(prompt: str, schema: dict) -> dict:
    return ai._ask(prompt, schema, system=WRITER, effort="low")


def _ask_with_images(text: str, images: list[tuple[str, str]], schema: dict) -> dict:
    import anthropic

    content: list[dict] = []
    for label, url in images:
        content.append({"type": "text", "text": label})
        content.append({"type": "image", "source": {"type": "url", "url": url}})
    content.append({"type": "text", "text": text})
    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    resp = client.beta.messages.create(
        model=config.AI_MODEL, max_tokens=8000, system=WRITER,
        messages=[{"role": "user", "content": content}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError("The AI declined this request.")
    return json.loads("".join(b.text for b in resp.content if b.type == "text"))


def _chunks(items: list, n: int):
    for i in range(0, len(items), n):
        yield items[i:i + n]


# ---------------- public ----------------

def write_listings(items: list[dict], shop_name: str, facts: str = "") -> dict[str, dict]:
    """Search title + meta description for products, collections or the home page.

    items: {id, kind, name, vendor?, type?, price_text?, description?, product_names?, brands?}
    Returns {id: {"title", "description", "by"}}: by is "ai" if both fields came from the AI."""
    out: dict[str, dict] = {}
    budget = title_budget(shop_name)
    ai_drafts: dict[str, dict] = {}
    if ai.enabled() and items:
        for chunk in _chunks(items, 20):
            slim = [{k: v for k, v in it.items() if v not in (None, "", [])} for it in chunk]
            try:
                for d in _ask(_seo_prompt(slim, shop_name, facts), SEO_SCHEMA)["items"]:
                    ai_drafts[str(d["id"])] = d
            except Exception as exc:  # noqa: BLE001 - fall back to plain rules
                log.warning("AI listing drafts failed, using plain rules: %s", exc)
    for it in items:
        src = " ".join([facts, it.get("description") or "", it["name"]])
        d = ai_drafts.get(str(it["id"])) or {}
        title = clean(d.get("title"))
        desc = clean(d.get("description"))
        by = "ai"
        if not ok_title(title, budget) or unsupported_claims(title, src):
            title, by = rule_title(it, shop_name), "rules"
        if not ok_desc(desc) or unsupported_claims(desc, src):
            desc, by = rule_description(it, facts, shop_name), "rules"
        out[str(it["id"])] = {"title": title, "description": desc, "by": by}
    return out


def write_intros(items: list[dict], shop_name: str, facts: str = "") -> dict[str, dict]:
    """Collection intro text (HTML). items: {id, name, product_names, brands, types, count}."""
    out: dict[str, dict] = {}
    ai_drafts: dict[str, str] = {}
    if ai.enabled() and items:
        for chunk in _chunks(items, 10):
            prompt = (
                f"Shop name: {shop_name}\nOwner's store facts: {facts or '(none given)'}\n\n"
                f"Write an intro for each collection page: {INTRO_MIN_WORDS}-{INTRO_MAX_WORDS} words that help a shopper choose, "
                "based only on the products, brands and types listed. Mention 2-4 real product names. "
                "If useful, say who each kind of product suits. Plain text, short paragraphs.\n\n"
                f"Collections (JSON):\n{json.dumps(chunk, ensure_ascii=False, indent=1)}"
            )
            try:
                for d in _ask(prompt, INTRO_SCHEMA)["items"]:
                    ai_drafts[str(d["id"])] = d["intro"]
            except Exception as exc:  # noqa: BLE001
                log.warning("AI intro drafts failed, using plain rules: %s", exc)
    for it in items:
        text = (ai_drafts.get(str(it["id"])) or "").strip()
        src = " ".join([facts, it["name"], " ".join(it.get("product_names") or [])])
        words = len(text.split())
        if text and INTRO_MIN_WORDS <= words <= INTRO_MAX_WORDS + 20 and not unsupported_claims(text, src) and not shouty(text):
            body = "".join(f"<p>{html.escape(p.strip(), quote=False)}</p>" for p in re.split(r"\n\s*\n", text) if p.strip())
            out[str(it["id"])] = {"html": body, "by": "ai"}
        else:
            out[str(it["id"])] = {"html": rule_intro(it, facts), "by": "rules"}
    return out


def write_alts(items: list[dict]) -> dict[str, dict]:
    """Alt text for product images. items: {id, name, position, image_url?}. With AI, Claude looks at the
    image and describes it (product name first); otherwise the product name (+ view number)."""
    out: dict[str, dict] = {}
    ai_drafts: dict[str, str] = {}
    with_images = [it for it in items if it.get("image_url")]
    if ai.enabled() and with_images:
        for chunk in _chunks(with_images, 8):
            images = [(f"Image id {it['id']} (product: {it['name']}, image {it.get('position') or 1})", _small(it["image_url"])) for it in chunk]
            text = (f"Write alt text for each image above: start with the product name, then what the image shows "
                    f"(angle, colour, detail, in use), {ALT_MAX} characters or fewer. Don't start with 'Image of'. "
                    f"Ids: {[it['id'] for it in chunk]}")
            try:
                for d in _ask_with_images(text, images, ALT_SCHEMA)["items"]:
                    ai_drafts[str(d["id"])] = d["alt"]
            except Exception as exc:  # noqa: BLE001
                log.warning("AI alt text failed, using product names: %s", exc)
    for it in items:
        alt = clean(ai_drafts.get(str(it["id"])))
        if ok_alt(alt) and not unsupported_claims(alt, it["name"]):
            out[str(it["id"])] = {"alt": alt, "by": "ai"}
        else:
            out[str(it["id"])] = {"alt": rule_alt(it), "by": "rules"}
    return out


def _small(url: str) -> str:
    """Shopify CDN images resize with ?width=; a small copy is enough to describe and costs less."""
    return url + ("&" if "?" in url else "?") + "width=640"
