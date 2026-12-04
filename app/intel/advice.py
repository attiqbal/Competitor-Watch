"""What to improve, and how to win each competitor's customers — every point backed by evidence.

With an Anthropic key, Claude writes the advice from the numbered evidence and must cite it.
Each point is then checked: it has to cite real evidence ids, every number in its claim has to
appear in that evidence, and it can't name a site we have no data on. Points that fail are dropped
(and logged), and rule-based points, which are built from the evidence directly, fill any gaps.
Without a key the rule-based advice is used on its own.
"""

from __future__ import annotations

import logging

from app import ai
from app.diff import _money
from app.intel.evidence import Evidence, check_claim

log = logging.getLogger(__name__)

SYSTEM = (
    "You are a sharp growth adviser for small UK businesses with a website: online shops, and also service, "
    "education, SaaS and local businesses. You write in plain British English for a busy owner who is not an SEO expert. You are given numbered evidence (E1, E2, ...) collected from "
    "search data and the shops' own pages. Rules you must follow:\n"
    "1. Every point must cite the evidence ids it relies on, in its evidence list.\n"
    "2. Only use numbers that appear in the evidence you cite, written the same way. Do not calculate new numbers.\n"
    "3. Only name competitors and websites that appear in the evidence.\n"
    "4. Search traffic figures are estimates: say 'about' or 'an estimated'.\n"
    "5. Be specific and practical: name the product, search, price or page, and the concrete action, "
    "including where in their site builder to do it when the evidence names the platform (for example Shopify or "
    "WordPress); never give Shopify steps for a site that isn't on Shopify.\n"
    "6. If the evidence doesn't support a point, leave it out. Fewer, solid points beat many weak ones."
)

_EV = {"type": "array", "items": {"type": "string"}, "description": "Evidence ids this point relies on, e.g. [\"E3\", \"E7\"]."}
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["site_summary", "headline", "headline_evidence", "improvements", "win_their_customers"],
    "properties": {
        "site_summary": {"type": "string", "description": "One or two sentences on what the store sells and who for."},
        "headline": {"type": "string", "description": "One sentence: where the store stands against its competitors."},
        "headline_evidence": _EV,
        "improvements": {
            "type": "array",
            "description": "3 to 6 improvements to the owner's store, most valuable first.",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title", "why", "how", "impact", "effort", "evidence"],
                "properties": {
                    "title": {"type": "string"},
                    "why": {"type": "string", "description": "The facts that make this worth doing."},
                    "how": {"type": "string", "description": "Step-by-step: what to do, where."},
                    "impact": {"type": "string", "enum": ["high", "medium", "low"]},
                    "effort": {"type": "string", "enum": ["quick", "medium", "big"]},
                    "evidence": _EV,
                },
            },
        },
        "win_their_customers": {
            "type": "array",
            "description": "One or two tactics per competitor for winning its customers.",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["competitor", "tactic", "strengths", "weaknesses", "evidence"],
                "properties": {
                    "competitor": {"type": "string", "description": "The competitor's domain, exactly as in the evidence."},
                    "tactic": {"type": "string"},
                    "strengths": {"type": "array", "items": {"type": "string"}, "description": "Up to 3 things this competitor does better than the owner."},
                    "weaknesses": {"type": "array", "items": {"type": "string"}, "description": "Up to 3 openings the owner can use."},
                    "evidence": _EV,
                },
            },
        },
    },
}


def generate(report: dict, ev: Evidence) -> dict:
    rules = rule_based(report, ev)
    if not ai.enabled() or not ev.items:
        rules["grounding"] = {"method": "rules", "checked": 0, "dropped": []}
        return rules
    try:
        raw = ai._ask(_prompt(report, ev), SCHEMA, system=SYSTEM, effort="medium")
    except Exception as exc:  # noqa: BLE001 - fall back so the report always renders
        log.exception("AI advice failed: %s", exc)
        rules["grounding"] = {"method": "rules", "checked": 0, "dropped": [], "note": "AI unavailable"}
        return rules
    return verify(raw, report, ev, rules)


def _platform(report: dict) -> str:
    audit = (report.get("you") or {}).get("seo_audit") or {}
    return audit.get("platform") or "other"


def _platform_note(report: dict) -> str:
    audit = (report.get("you") or {}).get("seo_audit") or {}
    names = {"shopify": "Shopify", "woocommerce": "WordPress with WooCommerce", "wordpress": "WordPress", "wix": "Wix",
             "squarespace": "Squarespace", "webflow": "Webflow"}
    bits = []
    if audit.get("platform") in names:
        bits.append(f"built on {names[audit['platform']]}")
    if audit.get("site_kind") == "site":
        bits.append("not an online shop (services, education or similar)")
    return f" ({'; '.join(bits)})" if bits else ""


def _how(report: dict, shopify: str, wordpress: str, other: str) -> str:
    p = _platform(report)
    return shopify if p == "shopify" else wordpress if p in ("wordpress", "woocommerce") else other


def _prompt(report: dict, ev: Evidence) -> str:
    you = (report.get("you") or {}).get("domain") or report.get("domain")
    comps = [c["domain"] for c in report.get("competitors") or []]
    lines = [f"{e['id']}: {e['text']} [{e['source']}]" for e in ev.items]
    return (
        f"The owner's site is {you}{_platform_note(report)}. Its competitors: {', '.join(comps) or 'none found'}.\n\n"
        "Evidence:\n" + "\n".join(lines) + "\n\n"
        "Write: what the store sells and who for; where it stands; 3-6 improvements to its own store "
        "(e.g. searches to target, page fixes, pricing, getting named in AI answers, earning links); and for each "
        "competitor, how to win its customers, with its strengths and the openings it leaves. Cite evidence ids for every point."
    )


def verify(raw: dict, report: dict, ev: Evidence, rules: dict) -> dict:
    known = {(report.get("you") or {}).get("domain") or report.get("domain")} | {c["domain"] for c in report.get("competitors") or []}
    known |= {e["domain"] for e in ev.items if e.get("domain")}
    known.discard(None)
    dropped: list[dict] = []
    checked = 0

    def ok(text: str, cited: list[str], what: str) -> bool:
        nonlocal checked
        checked += 1
        problem = check_claim(text, cited, ev, known)
        if problem:
            dropped.append({"item": what, "problem": problem})
            log.info("Dropped advice '%s': %s", what, problem)
            return False
        return True

    improvements = [
        i for i in raw.get("improvements") or []
        if ok(f"{i['title']} {i['why']}", i.get("evidence") or [], i["title"])
    ]
    wins = []
    for w in raw.get("win_their_customers") or []:
        if w.get("competitor") not in known:
            dropped.append({"item": w.get("tactic", "")[:60], "problem": f"unknown competitor {w.get('competitor')}"})
            continue
        if not ok(w["tactic"], w.get("evidence") or [], w["tactic"][:60]):
            continue
        w["strengths"] = [s for s in w.get("strengths") or [] if ok(s, w.get("evidence") or [], s[:60])][:3]
        w["weaknesses"] = [s for s in w.get("weaknesses") or [] if ok(s, w.get("evidence") or [], s[:60])][:3]
        wins.append(w)

    headline = raw.get("headline") or ""
    if not ok(headline, raw.get("headline_evidence") or [], "headline"):
        headline = rules["headline"]

    # Top up from the rules where the AI's points didn't survive.
    if len(improvements) < 3:
        have = {i["title"].lower() for i in improvements}
        improvements += [r for r in rules["improvements"] if r["title"].lower() not in have][: 3 - len(improvements)]
    covered = {w["competitor"] for w in wins}
    wins += [r for r in rules["win_their_customers"] if r["competitor"] not in covered]

    summary = raw.get("site_summary") or rules["site_summary"]
    if not ok(summary, [e for e in ev.find(topic="niche")] or ["E1"], "site_summary"):
        summary = rules["site_summary"]
    return {
        "site_summary": summary,
        "headline": headline,
        "headline_evidence": raw.get("headline_evidence") if headline == raw.get("headline") else rules.get("headline_evidence", []),
        "improvements": improvements[:6],
        "win_their_customers": wins,
        "grounding": {"method": "ai", "checked": checked, "dropped": dropped},
    }


# ---------- rules: built straight from the evidence ----------

def rule_based(report: dict, ev: Evidence) -> dict:
    you = report.get("you") or {}
    me = you.get("domain") or report.get("domain")
    site = you.get("site") or {}
    comps = report.get("competitors") or []
    niche = report.get("niche") or {}
    imp: list[dict] = []

    def first(**refs) -> list[str]:
        return ev.find(**refs)[:1]

    if site.get("noindex"):
        imp.append({
            "title": "Let Google show your home page",
            "why": "Your home page tells Google not to list it (noindex), so you can't be found for your own name.",
            "how": _how(report, "In Shopify admin, check Online Store > Preferences and any SEO app for a 'hide from search engines' setting, and remove it.",
                        "In WordPress, untick Settings > Reading > 'Discourage search engines', and check Yoast or Rank Math for a noindex setting on the home page.",
                        "Remove the 'noindex' robots meta tag (or X-Robots-Tag header) from your home page; your site builder or SEO plugin usually has a 'hide from search engines' setting."),
            "impact": "high", "effort": "quick", "evidence": first(domain=me, topic="noindex"),
        })
    close = [o for o in report.get("opportunities") or [] if o.get("kind") == "striking"][:3]
    if close:
        imp.append({
            "title": "Move up on the searches you're nearly winning",
            "why": "You already rank for " + ", ".join(f'"{o["keyword"]}" (#{o["your_rank"]}, {o.get("volume", 0):,} searches/month)' for o in close)
                   + ". Pages that are this close usually move up fastest.",
            "how": "Improve the page that already ranks rather than making a new one: use the exact phrase in its title, main heading "
                   "and first sentence, add more useful detail and a short FAQ, and link to it from your menu or home page. "
                   "The opportunities list at the top of this report names each page.",
            "impact": "high", "effort": "quick",
            "evidence": [i for o in close for i in ev.find(topic="opportunity", keyword=o["keyword"])],
        })
    gaps = report.get("keyword_gaps") or []
    if gaps:
        top = gaps[:3]
        imp.append({
            "title": "Win the searches your competitors win",
            "why": "Competitors rank for " + ", ".join(
                f'"{g["keyword"]}" ({g.get("volume", 0):,} searches/month, {g["competitors"][0]["domain"]} #{g["competitors"][0]["rank"]})'
                if g.get("competitors") else f'"{g["keyword"]}" ({g.get("volume", 0):,} searches/month)' for g in top) + ", and you don't.",
            "how": "For each search, make one page that answers it: a collection page for product searches, a guide for questions. "
                   "Use the phrase in the page title, the main heading and the first sentence, and link to it from your home page.",
            "impact": "high", "effort": "medium",
            "evidence": [i for g in top for i in ev.find(topic="gap", keyword=g["keyword"])],
        })
    vis = report.get("ai_visibility") or {}
    if vis.get("answers_checked"):
        share = vis.get("share") or []
        mine = next((s for s in share if s.get("is_you")), None)
        leader = next((s for s in share if not s.get("is_you")), None)
        if mine is not None and leader and leader["mentions"] > mine["mentions"]:
            others = [o["domain"] for o in (vis.get("often_cited_elsewhere") or [])[:3]]
            imp.append({
                "title": "Get recommended by ChatGPT, Gemini and Google's AI answers",
                "why": f"Shoppers asking AI about {niche.get('label') or 'your products'} heard about {leader['domain']} in {leader['mentions']} of {leader['answers']} answers, "
                       f"and about you in {mine['mentions']}.",
                "how": "AI answers lean on pages that compare and review shops. "
                       + (f"Ask to be included on the sites they cite most ({', '.join(others)}). " if others else "Get listed in 'best of' round-ups and gift guides. ")
                       + "Add a clear FAQ and an 'about our products' section that says plainly what you sell, who for and why it's different, and keep your shop name the same everywhere.",
                "impact": "high", "effort": "medium",
                "evidence": ev.find(domain=me, topic="ai_share") + ev.find(domain=leader["domain"], topic="ai_share") + [e for o in others for e in ev.find(domain=o, topic="ai_other")],
            })
    if site and not site.get("error") and not site.get("meta_description"):
        imp.append({
            "title": "Add a meta description to your home page",
            "why": "Your home page has none, so Google picks random text to show under your link and fewer people click.",
            "how": _how(report, "Shopify admin > Online Store > Preferences > Home page meta description.",
                        "Edit the home page > Yoast/Rank Math box > Meta description.",
                        "Set the home page's meta description in your site builder's SEO settings.")
                   + " Say what you offer, who for, and one reason to choose you.",
            "impact": "medium", "effort": "quick", "evidence": first(domain=me, topic="meta"),
        })
    title = site.get("title") or ""
    if site and not site.get("error") and (len(title) < 30 or len(title) > 65):
        imp.append({
            "title": "Rewrite your home page title",
            "why": f"It is {len(title)} characters long; titles of 30 to 65 characters that start with what you sell get more clicks.",
            "how": _how(report, "Shopify admin > Online Store > Preferences > Home page title.", "Edit the home page > Yoast/Rank Math box > SEO title.",
                        "Set the home page title in your site builder's SEO settings.")
                   + " Put the words people search for first"
                   + (f" (for example \"{niche['label'].title()}\")" if niche.get("label") else "") + ", then your business name.",
            "impact": "medium", "effort": "quick", "evidence": first(domain=me, topic="title"),
        })
    if site.get("products_checked") and site.get("products_with_price_data", 0) < site["products_checked"]:
        imp.append({
            "title": "Make your prices visible to Google",
            "why": f"Only {site.get('products_with_price_data', 0)} of {site['products_checked']} product pages we read publish a price Google can read, so those products can't show prices in search or Google Shopping.",
            "how": _how(report, "Use a theme that outputs Product structured data (most Shopify 2.0 themes do), or add an SEO app that does,",
                        "WooCommerce adds Product data; if it's missing, check Yoast WooCommerce SEO or Rank Math is active,",
                        "Add Product structured data (JSON-LD) with name, price, currency and availability to each product page,")
                   + " then test a product page in Google's Rich Results Test.",
            "impact": "medium", "effort": "medium", "evidence": first(domain=me, topic="price_data"),
        })
    pricier = [m for m in report.get("price_matches") or [] if m["diff_pct"] <= -10]
    if pricier:
        m = pricier[0]
        cur = m.get("currency")
        imp.append({
            "title": f"Check your price on {m['your_product']}",
            "why": f"{m['competitor']} sells a similar product, \"{m['their_product']}\", for {_money(m['their_price'], cur)} against your {_money(m['your_price'], cur)} ({m['diff_pct']:+d}%).",
            "how": "Either match it, or make the difference obvious on your product page: size, ingredients, where it's made, reviews, free gift wrap or delivery.",
            "impact": "medium", "effort": "quick", "evidence": [e for e in ev.find(domain=m["competitor"], topic="price_match")][:1],
        })
    my_links = (you.get("backlinks") or {}).get("referring_domains")
    best = max((c for c in comps if c.get("backlinks")), key=lambda c: c["backlinks"]["referring_domains"], default=None)
    if my_links is not None and best and best["backlinks"]["referring_domains"] > max(2 * my_links, my_links + 20):
        imp.append({
            "title": "Earn more links from other websites",
            "why": f"{best['domain']} has {best['backlinks']['referring_domains']:,} websites linking to it; you have {my_links:,}. Links are one of the main reasons Google trusts a shop.",
            "how": "Pitch your products to gift guides and local press, join maker directories, and offer samples to bloggers in your niche. One good link a week adds up.",
            "impact": "medium", "effort": "big",
            "evidence": ev.find(domain=me, topic="backlinks") + ev.find(domain=best["domain"], topic="backlinks"),
        })
    if not imp:
        imp.append({
            "title": "Keep your best product pages fresh",
            "why": "Your basics look fine in what we checked.",
            "how": "Add sizing, materials, delivery times and reviews to your best sellers, and check back next week in your digest.",
            "impact": "low", "effort": "medium", "evidence": first(domain=me, topic="title") or ["E1"],
        })

    wins = [_win(report, c, ev) for c in comps]
    headline, h_ev = _headline(report, ev)
    summary = (
        f"{me} sells {niche['label']}" + (f" to {niche['audience']}" if niche.get("audience") else "") + "."
        if niche.get("label") else (site.get("meta_description") or site.get("title") or me)
    )
    return {
        "site_summary": summary,
        "headline": headline,
        "headline_evidence": h_ev,
        "improvements": imp[:6],
        "win_their_customers": wins,
    }


def _headline(report: dict, ev: Evidence) -> tuple[str, list[str]]:
    you = report.get("you") or {}
    me = you.get("domain") or report.get("domain")
    comps = report.get("competitors") or []
    if not comps:
        return "Add a competitor or two to compare against.", []
    if report.get("search_data") and you.get("traffic") is not None:
        ahead = [c for c in comps if (c.get("traffic") or 0) > (you.get("traffic") or 0)]
        top = max(comps, key=lambda c: c.get("traffic") or 0)
        if not ahead:
            return (f"You get more Google visits than all {len(comps)} competitors we found.",
                    ev.find(domain=me, topic="search") + [e for c in comps for e in ev.find(domain=c["domain"], topic="search")])
        return (f"{len(ahead)} of {len(comps)} competitors get more Google visits than you; {top['domain']} gets the most, about {top.get('traffic', 0):,} a month against your {you.get('traffic', 0):,}.",
                ev.find(domain=me, topic="search") + ev.find(domain=top["domain"], topic="search"))
    return f"We compared your store with {len(comps)} competitors.", [e for c in comps for e in ev.find(domain=c["domain"], topic="why")][:3]


def _win(report: dict, c: dict, ev: Evidence) -> dict:
    you = report.get("you") or {}
    d = c["domain"]
    strengths, weaknesses, tactics, cited = [], [], [], []
    cited += ev.find(domain=d, topic="why")[:1]

    if report.get("search_data") and c.get("traffic") is not None and you.get("traffic") is not None:
        if c["traffic"] > you["traffic"]:
            strengths.append(f"More Google visits: about {c['traffic']:,} a month against your {you['traffic']:,}.")
        elif c["traffic"] < you["traffic"]:
            weaknesses.append(f"Fewer Google visits than you: about {c['traffic']:,} a month against your {you['traffic']:,}.")
        cited += ev.find(domain=d, topic="search") + ev.find(domain=you.get("domain"), topic="search")

    pp = c.get("price_position")
    if pp:
        cited += ev.find(domain=d, topic="price_position")
        if pp["label"] == "cheaper":
            strengths.append(f"Cheaper on typical items ({pp['diff_pct']:+d}%).")
            tactics.append("They win on price, so don't race them down: lead with what makes yours better (materials, size, reviews) and add value they don't, like bundles, gift wrap or free delivery over a threshold.")
        elif pp["label"] == "pricier":
            weaknesses.append(f"More expensive on typical items ({pp['diff_pct']:+d}%).")
            tactics.append("You're cheaper on typical items: say so. Put the price advantage in your product titles, Google Shopping ads and home page banner, aimed at the searches they rank for.")
        else:
            tactics.append("Prices are about the same, so the decision comes down to trust: show reviews, delivery times and your returns promise near the add-to-basket button.")

    kws = [k for k in (c.get("top_keywords") or []) if k.get("keyword")]
    gap_kws = [g for g in report.get("keyword_gaps") or [] if any(x["domain"] == d for x in g["competitors"])]
    if gap_kws:
        g = gap_kws[0]
        rank = next(x["rank"] for x in g["competitors"] if x["domain"] == d)
        strengths.append(f"Ranks #{rank} for \"{g['keyword']}\" ({g.get('volume', 0):,} searches/month), where you don't.")
        tactics.append(f"Go after \"{g['keyword']}\": build a page for it that's more useful than theirs (more choice, clearer photos, a short buying guide).")
        cited += ev.find(topic="gap", keyword=g["keyword"])
    elif kws:
        k = kws[0]
        strengths.append(f"Ranks #{k['rank']} for \"{k['keyword']}\".")
        cited += ev.find(domain=d, topic="top_keyword", keyword=k["keyword"])

    s = c.get("site") or {}
    if s.get("promo"):
        tactics.append(f"They're running a home-page offer (\"{s['promo'][:80]}\"). Watch your digest for when it ends and be ready with your own offer that week.")
        cited += ev.find(domain=d, topic="promo")

    vis = report.get("ai_visibility") or {}
    row = next((r for r in vis.get("share") or [] if r["domain"] == d), None)
    mine = next((r for r in vis.get("share") or [] if r.get("is_you")), None)
    if row and mine and vis.get("answers_checked"):
        if row["mentions"] > mine["mentions"]:
            strengths.append(f"Named or cited in {row['mentions']} of {row['answers']} AI answers; you in {mine['mentions']}.")
        elif row["mentions"] < mine["mentions"]:
            weaknesses.append(f"Named or cited in only {row['mentions']} of {row['answers']} AI answers; you in {mine['mentions']}.")
        cited += ev.find(domain=d, topic="ai_share") + ev.find(domain=mine["domain"], topic="ai_share")

    if not tactics:
        tactics.append("Watch their new products and price changes in your weekly digest, and answer quickly when they make a move.")
    return {
        "competitor": d,
        "tactic": " ".join(tactics[:2]),
        "strengths": strengths[:3],
        "weaknesses": weaknesses[:3],
        "evidence": list(dict.fromkeys(cited)),
    }
