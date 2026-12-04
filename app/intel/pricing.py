"""Compare prices: overall price position, and like-for-like product matches.

Product matching is by name: the words two product names share, ignoring brand words and filler,
must cover at least half of the shorter name. It's deliberately cautious: a wrong match is worse
than no match, because advice is built on it.
"""

from __future__ import annotations

import re

from app.intel import niche as niche_mod

FILLER = niche_mod.STOPWORDS | {"cl", "ml", "g", "kg", "cm", "mm", "oz", "l"}


def _words(name: str | None, brand: set[str]) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (name or "").lower())
    return {niche_mod._stem(w) for w in words if w not in FILLER and w not in brand and not w.isdigit() and len(w) > 1}


def match_products(yours: list[dict], theirs: list[dict], your_brand: set[str] | None = None, their_brand: set[str] | None = None) -> list[dict]:
    """Best one-to-one matches between two product lists ({name, price, currency, url?})."""
    pairs = []
    for a in yours:
        wa = _words(a.get("name"), your_brand or set())
        if not wa or a.get("price") is None:
            continue
        for b in theirs:
            wb = _words(b.get("name"), their_brand or set())
            if not wb or b.get("price") is None:
                continue
            if (a.get("currency") and b.get("currency")) and a["currency"] != b["currency"]:
                continue
            overlap = len(wa & wb) / min(len(wa), len(wb))
            if overlap >= 0.5 and len(wa & wb) >= 1:
                pairs.append((overlap, a, b))
    pairs.sort(key=lambda p: -p[0])
    used_a, used_b, out = set(), set(), []
    for score, a, b in pairs:
        if id(a) in used_a or id(b) in used_b:
            continue
        used_a.add(id(a))
        used_b.add(id(b))
        diff = (b["price"] - a["price"]) / a["price"] * 100 if a["price"] else 0
        out.append({
            "your_product": a["name"],
            "your_price": a["price"],
            "their_product": b["name"],
            "their_price": b["price"],
            "currency": a.get("currency") or b.get("currency"),
            "diff_pct": round(diff),
            "match": round(score, 2),
            "url": b.get("url"),
        })
    return out


def position(your_median: float | None, their_median: float | None) -> dict | None:
    """How a competitor's typical price compares with yours."""
    if not your_median or not their_median:
        return None
    diff = (their_median - your_median) / your_median * 100
    label = "similar" if abs(diff) < 10 else ("cheaper" if diff < 0 else "pricier")
    return {"label": label, "diff_pct": round(diff)}
