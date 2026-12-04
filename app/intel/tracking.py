"""What changed at a competitor between two daily checks, beyond the basics in app/diff.py:
sales (a "was" price appearing), promotions in the home-page banner, price history, and how
important each change is for the weekly digest.
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup

from app.intel import store

_MONEY = re.compile(r"(?:£|\$|€|GBP|USD|EUR)\s?(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)")
_PROMO = re.compile(
    r"(\d{1,2}\s?% off|\bsale\b|free (?:uk )?(?:delivery|shipping)|discount|\bcode\b|black friday|cyber monday|"
    r"clearance|buy one get|bogof|\bbundle\b|half price|save \d)",
    re.I,
)


# ---------- extra fields read from each page (called by crawler.parse_page) ----------

def _amounts(text: str) -> list[float]:
    out = []
    for m in _MONEY.finditer(text or ""):
        try:
            out.append(float(m.group(1).replace(",", "")))
        except ValueError:
            pass
    return out


def page_extras(soup: BeautifulSoup, kind: str, price: float | None = None) -> dict:
    """compare_at (the crossed-out 'was' price) on product pages; promo banner text on the home page."""
    if kind == "product":
        was: list[float] = []
        for el in soup.find_all(["s", "del", "strike"]):
            was += _amounts(el.get_text(" ", strip=True))
        for el in soup.find_all(class_=re.compile(r"compare|price--regular|was-price|price-was|old-price|price__was", re.I)):
            was += _amounts(el.get_text(" ", strip=True))
        for el in soup.find_all(attrs={"data-compare-price": True}):
            was += _amounts("£" + str(el["data-compare-price"]))
        was = [w for w in was if price is None or w > price]
        return {"compare_at": max(was) if was and price is not None else None}
    if kind == "home":
        texts = []
        for el in soup.find_all(class_=re.compile(r"announcement|promo|banner-text|top-bar|topbar|ticker", re.I)):
            t = " ".join(el.get_text(" ", strip=True).split())
            if t and len(t) <= 300 and t not in texts:
                texts.append(t)
        promo = " | ".join(texts)[:300] or None
        return {"promo": promo}
    return {}


# ---------- changes from those fields ----------

def _money(v: float | None, cur: str | None) -> str:
    from app.diff import _money as fmt

    return fmt(v, cur)


def extra_changes(old_pages: dict[str, dict], new_pages: dict[str, dict]) -> list[dict]:
    changes = []
    for url, new in new_pages.items():
        old = old_pages.get(url)
        if not old:
            continue
        a, b = old["snapshot"], new["snapshot"]
        label = b.get("name") or b.get("h1") or url
        if new["kind"] == "product":
            was_sale = bool(a.get("compare_at") and a.get("price") and a["compare_at"] > a["price"])
            on_sale = bool(b.get("compare_at") and b.get("price") and b["compare_at"] > b["price"])
            if on_sale and not was_sale:
                pct = round((b["compare_at"] - b["price"]) / b["compare_at"] * 100)
                changes.append({
                    "category": "promotion", "kind": "sale_started", "page_url": url, "old": b["compare_at"], "new": b["price"],
                    "summary": f"{label} is on sale: {_money(b['price'], b.get('currency'))} "
                               f"(was {_money(b['compare_at'], b.get('currency'))}, {pct}% off)",
                })
            elif was_sale and not on_sale:
                changes.append({
                    "category": "promotion", "kind": "sale_ended", "page_url": url, "old": a.get("price"), "new": b.get("price"),
                    "summary": f"{label}: sale ended, now {_money(b.get('price'), b.get('currency'))}",
                })
        elif new["kind"] == "home":
            p0, p1 = (a.get("promo") or "").strip(), (b.get("promo") or "").strip()
            if p1 and p1 != p0 and "promo" in a:
                is_offer = bool(_PROMO.search(p1))
                changes.append({
                    "category": "promotion" if is_offer else "page",
                    "kind": "promo_started" if is_offer else "banner_changed",
                    "page_url": url, "old": p0 or None, "new": p1,
                    "summary": f'Home page banner now says: "{p1[:160]}"',
                })
            elif p0 and not p1 and "promo" in b and _PROMO.search(p0):
                changes.append({
                    "category": "promotion", "kind": "promo_ended", "page_url": url, "old": p0, "new": None,
                    "summary": f'Home page offer removed (was: "{p0[:120]}")',
                })
    return changes


def record_prices(competitor_id: int, pages: dict[str, dict]) -> None:
    rows = [
        {"url": u, "name": p["snapshot"].get("name"), "price": p["snapshot"].get("price"),
         "compare_at": p["snapshot"].get("compare_at"), "currency": p["snapshot"].get("currency")}
        for u, p in pages.items()
        if p["kind"] == "product" and p["snapshot"].get("price") is not None
    ]
    if rows:
        store.add_prices(competitor_id, rows)


def price_context(competitor_id: int, url: str, price: float | None) -> str | None:
    """'lowest price in 90 days' style note for a price change, from our own history."""
    hist = [h["price"] for h in store.price_history(competitor_id, url) if h["price"] is not None]
    if price is None or len(hist) < 3:
        return None
    if price <= min(hist):
        return "lowest price we've seen"
    if price >= max(hist):
        return "highest price we've seen"
    return None


# ---------- keyword moves ----------

def keyword_changes(old: dict[str, dict] | None, new: dict[str, dict], yours: dict[str, dict] | None = None, min_volume: int = 50) -> list[dict]:
    """Ranking moves worth telling a merchant about, between two weekly snapshots of a competitor.
    `yours` (your own rankings) lets us flag the moves that hit searches you also compete on."""
    if old is None:
        return []
    yours = yours or {}
    changes = []

    def note(kw: str) -> str:
        r = (yours.get(kw) or {}).get("rank")
        return f" — you're #{r}" if r else ""

    for kw, info in new.items():
        if (info.get("volume") or 0) < min_volume or not info.get("rank"):
            continue
        before = (old.get(kw) or {}).get("rank")
        now = info["rank"]
        vol = f"{info['volume']:,} searches/month"
        if before is None and now <= 10:
            changes.append({"kind": "keyword_new_top10", "summary": f'Now ranks #{now} on Google for "{kw}" ({vol}){note(kw)}', "old": None, "new": now, "keyword": kw})
        elif before and before > 10 and now <= 10:
            changes.append({"kind": "keyword_up", "summary": f'Moved up from #{before} to #{now} for "{kw}" ({vol}){note(kw)}', "old": before, "new": now, "keyword": kw})
        elif before and before <= 3 and now > 10:
            changes.append({"kind": "keyword_down", "summary": f'Dropped from #{before} to #{now} for "{kw}" ({vol}){note(kw)}', "old": before, "new": now, "keyword": kw})
    for kw, info in old.items():
        if kw not in new and (info.get("rank") or 99) <= 5 and (info.get("volume") or 0) >= min_volume:
            changes.append({"kind": "keyword_lost", "summary": f'No longer in the top 30 for "{kw}" (was #{info["rank"]}){note(kw)}', "old": info["rank"], "new": None, "keyword": kw})
    for c in changes:
        c["category"] = "keywords"
        c["page_url"] = None
        c["volume"] = (new.get(c["keyword"]) or old.get(c["keyword"]) or {}).get("volume")
        c["you_rank"] = (yours.get(c["keyword"]) or {}).get("rank")
    return changes


# ---------- importance ----------

def _num(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def importance(ch: dict) -> int:
    """3 = act on it, 2 = worth knowing, 1 = background. Works on change dicts and DB rows."""
    kind = ch["kind"]
    summary = ch["summary"] if "summary" in ch.keys() else ""
    old = _num(ch["old_value"] if "old_value" in ch.keys() else ch.get("old"))
    new = _num(ch["new_value"] if "new_value" in ch.keys() else ch.get("new"))
    if kind in ("price_drop", "price_rise") and old and new:
        pct = abs(new - old) / old * 100
        return 3 if pct >= 15 else 2 if pct >= 5 else 1
    if kind in ("sale_started", "promo_started", "noindex_changed"):
        return 3
    if kind in ("keyword_new_top10", "keyword_up"):
        return 3 if "you're #" in summary else 2
    if kind in ("keyword_lost", "keyword_down"):
        return 2 if "you're #" in summary else 1
    if kind == "new_product":
        return 2
    if kind in ("removed_product", "stock_change", "sale_ended", "promo_ended", "title_changed", "meta_description_changed"):
        return 2 if kind in ("removed_product", "sale_ended", "promo_ended") else 1
    return 1
