"""Plain-English explanations and advice from Claude.

If ANTHROPIC_API_KEY is not set, simple rule-based wording is used instead,
so the app still works end to end.
"""

from __future__ import annotations

import json
import logging

from app import config

log = logging.getLogger(__name__)

SYSTEM = (
    "You advise small UK business owners (online shops and service businesses) about their online competitors. "
    "Write in plain British English for a busy shop owner who is not an SEO expert. "
    "Be specific and practical: name the competitor, the product or keyword, and the concrete action. "
    "Only use facts present in the data you are given; if something is an estimate, say so. "
    "Never invent numbers, products or competitors."
)

ADVICE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["site_summary", "headline", "improvements", "win_their_customers"],
    "properties": {
        "site_summary": {"type": "string", "description": "One or two sentences on what this store sells and who for."},
        "headline": {"type": "string", "description": "One sentence: where the store stands against its competitors."},
        "improvements": {
            "type": "array",
            "description": "3 to 5 things to improve on the store, most valuable first.",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title", "why", "how"],
                "properties": {
                    "title": {"type": "string"},
                    "why": {"type": "string"},
                    "how": {"type": "string"},
                },
            },
        },
        "win_their_customers": {
            "type": "array",
            "description": "One or two tactics per competitor for winning its customers.",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["competitor", "tactic"],
                "properties": {
                    "competitor": {"type": "string"},
                    "tactic": {"type": "string"},
                },
            },
        },
    },
}

DIGEST_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["intro", "competitors"],
    "properties": {
        "intro": {"type": "string", "description": "Two sentences: the most important thing that happened this week."},
        "competitors": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "what_it_means", "what_to_do"],
                "properties": {
                    "name": {"type": "string"},
                    "what_it_means": {"type": "string", "description": "Plain-English read of this competitor's changes, 1-3 sentences."},
                    "what_to_do": {"type": "string", "description": "One concrete suggestion, or 'Nothing needed this week.'"},
                },
            },
        },
    },
}


def enabled() -> bool:
    return bool(config.ANTHROPIC_API_KEY)


def _ask(prompt: str, schema: dict, system: str = SYSTEM, effort: str = "low") -> dict:
    import anthropic  # imported here so the app starts even if the package is missing

    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    response = client.beta.messages.create(
        model=config.AI_MODEL,
        max_tokens=16000,
        system=system,
        messages=[{"role": "user", "content": prompt}],
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("The AI declined this request.")
    text = "".join(b.text for b in response.content if b.type == "text")
    return json.loads(text)


# ---------- the one-screen analysis ----------

def advise(report: dict) -> dict:
    if enabled():
        try:
            prompt = (
                "Here is data about a store and its competitors (search figures are DataForSEO estimates "
                "for Google UK; product data was read from each site's own pages).\n\n"
                f"{json.dumps(report, indent=1, default=str)}\n\n"
                "Tell the owner what their store is, where it stands, what to improve, and how to win "
                "customers from each competitor (for example: keywords to target, price points, product "
                "gaps, page improvements)."
            )
            return _ask(prompt, ADVICE_SCHEMA)
        except Exception as exc:  # noqa: BLE001 - fall back to rules so the report still renders
            log.exception("AI advice failed: %s", exc)
    return _rule_based_advice(report)


def _rule_based_advice(report: dict) -> dict:
    me = report.get("you") or {}
    site = me.get("site") or {}
    comps = report.get("competitors") or []
    improvements = []
    if not site.get("meta_description"):
        improvements.append({
            "title": "Add a meta description to your home page",
            "why": "Google shows it under your link. Without one, Google picks random text and fewer people click.",
            "how": "In your site builder's SEO settings (Shopify: Online Store > Preferences), write a 140-155 character description.",
        })
    title = site.get("title") or ""
    if len(title) < 30 or len(title) > 65:
        improvements.append({
            "title": "Rewrite your home page title",
            "why": f"It is {len(title)} characters long. 30-65 characters with your main product words works best.",
            "how": "Online Store > Preferences > Homepage title. Put what you sell first, then your brand name.",
        })
    if site.get("products_checked") and site.get("products_with_price_data", 0) < site["products_checked"]:
        improvements.append({
            "title": "Make sure product prices show in Google",
            "why": "Some of your product pages don't publish price data that Google can read.",
            "how": "Use a theme that outputs Product structured data, or an SEO app that adds it.",
        })
    gaps = report.get("keyword_gaps") or []
    if gaps:
        top = ", ".join(f'"{g["keyword"]}"' for g in gaps[:3])
        improvements.append({
            "title": "Target the searches your competitors win",
            "why": f"Competitors rank in Google's top 10 for {top} and you don't.",
            "how": "Create or improve a collection page or blog post for each phrase, using it in the title and first heading.",
        })
    if not improvements:
        improvements.append({
            "title": "Keep your product pages fresh",
            "why": "Your basics look fine. Fresh, detailed product pages are the next win.",
            "how": "Add sizing, materials, delivery times and reviews to your best sellers.",
        })
    win = []
    for c in comps:
        s = c.get("site") or {}
        if s.get("price_median") and site.get("price_median"):
            cheaper = s["price_median"] < site["price_median"]
            tactic = (
                "They are cheaper on typical items, so compete on quality, bundles and free delivery rather than price."
                if cheaper
                else "Your typical price is lower: say so clearly in ads and on product pages."
            )
        else:
            tactic = "Watch their new products and price changes in your weekly digest and respond quickly."
        win.append({"competitor": c.get("domain"), "tactic": tactic})
    return {
        "site_summary": site.get("meta_description") or site.get("title") or me.get("domain", ""),
        "headline": f"We compared your store with {len(comps)} competitors." if comps else "Add competitors to compare.",
        "improvements": improvements[:5],
        "win_their_customers": win,
    }


# ---------- the weekly digest ----------

def explain_changes(store_name: str | None, grouped: dict[str, list[str]]) -> dict:
    """grouped: {competitor name: [change summary, ...]}"""
    if enabled() and grouped:
        try:
            prompt = (
                f"The owner of {store_name or 'a Shopify store'} gets a weekly email about competitor changes. "
                "Here are this week's detected changes, by competitor:\n\n"
                f"{json.dumps(grouped, indent=1)}\n\n"
                "Explain what each competitor seems to be doing and suggest one response."
            )
            return _ask(prompt, DIGEST_SCHEMA)
        except Exception as exc:  # noqa: BLE001
            log.exception("AI digest failed: %s", exc)
    total = sum(len(v) for v in grouped.values())
    return {
        "intro": f"We spotted {total} change{'s' if total != 1 else ''} across your competitors this week."
        if total
        else "A quiet week: none of your competitors changed anything we track.",
        "competitors": [
            {"name": name, "what_it_means": f"{len(items)} change{'s' if len(items) != 1 else ''} this week.", "what_to_do": ""}
            for name, items in grouped.items()
        ],
    }
