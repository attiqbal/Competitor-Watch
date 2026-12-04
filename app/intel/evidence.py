"""Numbered facts ("evidence") built only from data we collected, and a checker that makes sure
every piece of advice cites them and doesn't bring in numbers or competitors of its own.
"""

from __future__ import annotations

import re

from app.diff import _money


class Evidence:
    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, text: str, source: str, **refs) -> str:
        eid = f"E{len(self.items) + 1}"
        self.items.append({"id": eid, "text": text, "source": source, **{k: v for k, v in refs.items() if v is not None}})
        return eid

    def ids(self) -> set[str]:
        return {e["id"] for e in self.items}

    def by_id(self) -> dict[str, dict]:
        return {e["id"]: e for e in self.items}

    def find(self, **refs) -> list[str]:
        return [e["id"] for e in self.items if all(e.get(k) == v for k, v in refs.items())]


SEARCH = "DataForSEO estimate, Google UK"
SITE = "read from the site's own pages"
AI = "AI answers checked via DataForSEO"


def build(report: dict) -> Evidence:
    ev = Evidence()
    you = report.get("you") or {}
    me = you.get("domain") or report.get("domain")
    site = you.get("site") or {}
    niche = report.get("niche") or {}

    if niche.get("label"):
        ev.add(f"{me} mainly sells {niche['label']} (category: {niche.get('category')}).", SITE, domain=me, topic="niche")
    if you.get("traffic") is not None and report.get("search_data"):
        ev.add(
            f"{me}: about {you.get('traffic', 0):,} Google visits a month, ranks for {you.get('keywords', 0):,} searches, "
            f"{you.get('top10', 0):,} of them in the top 10.", SEARCH, domain=me, topic="search")
    title = site.get("title") or ""
    if site and not site.get("error"):
        ev.add(f"{me} home page title is {len(title)} characters: \"{title}\".", SITE, domain=me, topic="title")
        if not site.get("meta_description"):
            ev.add(f"{me} home page has no meta description.", SITE, domain=me, topic="meta")
        if site.get("noindex"):
            ev.add(f"{me} home page is set to noindex, so Google is told not to show it.", SITE, domain=me, topic="noindex")
        if site.get("products_checked"):
            ev.add(
                f"{site.get('products_with_price_data', 0)} of {site['products_checked']} {me} product pages we read publish a price Google can read.",
                SITE, domain=me, topic="price_data")
        if site.get("price_median") is not None:
            cur = site.get("currency")
            ev.add(
                f"{me} typical price {_money(site['price_median'], cur)} (range {_money(site.get('price_low'), cur)}–{_money(site.get('price_high'), cur)}), "
                f"{site.get('product_count', 0):,} products in its sitemap.", SITE, domain=me, topic="prices")
    if you.get("backlinks"):
        b = you["backlinks"]
        ev.add(f"{me}: {b.get('referring_domains', 0):,} websites link to it.", "DataForSEO backlinks", domain=me, topic="backlinks")
    if you.get("seo_score") is not None:
        ev.add(f"{me} SEO audit score {you['seo_score']}/100.", "our SEO audit", domain=me, topic="seo_score")

    for c in report.get("competitors") or []:
        d = c["domain"]
        if c.get("why_competitor"):
            ev.add(f"{d} is a competitor: {c['why_competitor']}", "competitor discovery", domain=d, topic="why")
        if c.get("traffic") is not None and report.get("search_data") and "traffic" in c:
            ev.add(
                f"{d}: about {c.get('traffic', 0):,} Google visits a month, ranks for {c.get('keywords', 0):,} searches, "
                f"{c.get('top10', 0):,} in the top 10.", SEARCH, domain=d, topic="search")
        s = c.get("site") or {}
        if s.get("price_median") is not None:
            cur = s.get("currency")
            ev.add(
                f"{d} typical price {_money(s['price_median'], cur)} (range {_money(s.get('price_low'), cur)}–{_money(s.get('price_high'), cur)}), "
                f"{s.get('product_count', 0):,} products in its sitemap.", SITE, domain=d, topic="prices")
        pp = c.get("price_position")
        if pp:
            word = {"cheaper": "cheaper than", "pricier": "more expensive than", "similar": "priced about the same as"}[pp["label"]]
            ev.add(f"{d} is typically {word} {me} ({pp['diff_pct']:+d}% on typical price).", SITE, domain=d, topic="price_position")
        if s.get("title"):
            ev.add(f"{d} home page title: \"{s['title']}\".", SITE, domain=d, topic="title")
        if s.get("promo"):
            ev.add(f"{d} home page banner: \"{s['promo'][:160]}\".", SITE, domain=d, topic="promo")
        if c.get("backlinks"):
            b = c["backlinks"]
            ev.add(f"{d}: {b.get('referring_domains', 0):,} websites link to it.", "DataForSEO backlinks", domain=d, topic="backlinks")
        if c.get("seo_score") is not None:
            ev.add(f"{d} SEO audit score {c['seo_score']}/100.", "our SEO audit", domain=d, topic="seo_score")
        for kw in (c.get("top_keywords") or [])[:3]:
            ev.add(f"{d} ranks #{kw['rank']} for \"{kw['keyword']}\" ({kw.get('volume', 0):,} searches/month).", SEARCH, domain=d, topic="top_keyword", keyword=kw["keyword"])

    for g in (report.get("keyword_gaps") or [])[:10]:
        who = ", ".join(f"{x['domain']} #{x['rank']}" for x in g["competitors"][:3])
        yours = f"you rank #{g['your_rank']}" if g.get("your_rank") else "you don't rank"
        ev.add(f"\"{g['keyword']}\" ({g.get('volume', 0):,} searches/month): {who}; {yours}.", SEARCH, topic="gap", keyword=g["keyword"])

    for o in (report.get("opportunities") or [])[:10]:
        if o.get("your_rank"):
            text = (f"{me} ranks #{o['your_rank']} for \"{o['keyword']}\" ({o.get('volume', 0):,} searches/month)"
                    + (f" with {o['page']}" if o.get("page") else "") + ".")
        else:
            who = ", ".join(f"{x['domain']} #{x['rank']}" for x in (o.get("rivals") or [])[:3])
            text = f"\"{o['keyword']}\" ({o.get('volume', 0):,} searches/month): {who}; {me} doesn't rank."
        ev.add(text, SEARCH, topic="opportunity", keyword=o["keyword"])

    for m in (report.get("price_matches") or [])[:10]:
        cur = m.get("currency")
        ev.add(
            f"Similar product: your \"{m['your_product']}\" {_money(m['your_price'], cur)} vs {m['competitor']} \"{m['their_product']}\" "
            f"{_money(m['their_price'], cur)} ({m['diff_pct']:+d}%).", SITE, domain=m["competitor"], topic="price_match")

    vis = report.get("ai_visibility") or {}
    if vis.get("answers_checked"):
        for row in vis.get("share") or []:
            who = f"{me} (you)" if row.get("is_you") else row["domain"]
            ev.add(
                f"{who} was named or cited in {row['mentions']} of {row['answers']} AI answers about {niche.get('label') or 'your products'} "
                f"({', '.join(vis.get('engine_labels', {}).values())}).", AI, domain=row["domain"], topic="ai_share")
        for o in (vis.get("often_cited_elsewhere") or [])[:3]:
            ev.add(f"AI answers often cite {o['domain']} ({o['answers']} answers) — not one of your listed competitors.", AI, domain=o["domain"], topic="ai_other")
    return ev


# ---------- checking advice ----------

_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
_DOMAIN = re.compile(r"\b[a-z0-9][a-z0-9\-]*(?:\.[a-z0-9\-]+)*\.(?:co\.uk|org\.uk|com|net|org|uk|io|shop|store|co)\b", re.I)


def _numbers(text: str) -> set[str]:
    out = set()
    for m in _NUM.findall(text or ""):
        n = m.replace(",", "").rstrip(".")
        if "." in n:
            n = n.rstrip("0").rstrip(".")
        out.add(n)
    return out


def check_claim(text: str, cited: list[str], ev: Evidence, known_domains: set[str]) -> str | None:
    """Return why a claim isn't backed by its cited evidence, or None if it is."""
    by_id = ev.by_id()
    if not cited:
        return "cites no evidence"
    bad = [c for c in cited if c not in by_id]
    if bad:
        return f"cites unknown evidence {bad}"
    allowed = set()
    for c in cited:
        allowed |= _numbers(by_id[c]["text"])
    for n in _numbers(text):
        if n not in allowed and not (n.isdigit() and int(n) <= 10):
            return f"uses the number {n}, which isn't in its evidence"
    for d in _DOMAIN.findall(text or ""):
        d = d.lower().removeprefix("www.")
        if d not in known_domains and not any(d.endswith("." + k) or k.endswith("." + d) for k in known_domains):
            return f"mentions {d}, which isn't in the data"
    return None
