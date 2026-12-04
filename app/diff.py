"""Compare two crawls of the same competitor and describe what changed."""

from __future__ import annotations

from urllib.parse import urlparse


def _money(value, currency) -> str:
    if value is None:
        return "no price"
    symbol = {"GBP": "£", "USD": "$", "EUR": "€"}.get((currency or "").upper(), "")
    text = f"{value:,.2f}".rstrip("0").rstrip(".") if value != int(value) else f"{int(value):,}"
    return f"{symbol}{text}" if symbol else f"{text} {currency or ''}".strip()


def _label(url: str, snap: dict) -> str:
    return snap.get("name") or snap.get("h1") or urlparse(url).path


def compare(old_pages: dict[str, dict], new_pages: dict[str, dict], first_run: bool = False) -> list[dict]:
    """Return a list of change dicts: category, kind, summary, page_url, old, new."""
    changes: list[dict] = []
    if first_run:
        return changes

    # New and removed products come from the full sitemap list stored on the home page.
    old_home = next((p["snapshot"] for p in old_pages.values() if p["kind"] == "home"), {})
    new_home = next((p["snapshot"] for p in new_pages.values() if p["kind"] == "home"), {})
    if "product_urls" in old_home and "product_urls" in new_home:
        before_set, after_set = set(old_home["product_urls"]), set(new_home["product_urls"])
        added = [u for u in new_home["product_urls"] if u not in before_set]
        removed = [u for u in old_home["product_urls"] if u not in after_set]
        for url in added[:20]:
            snap = (new_pages.get(url) or {}).get("snapshot") or {}
            price = _money(snap.get("price"), snap.get("currency")) if snap.get("price") is not None else None
            summary = f"New product: {_label(url, snap)}" + (f" at {price}" if price else "")
            changes.append({"category": "product", "kind": "new_product", "summary": summary, "page_url": url, "old": None, "new": snap.get("price")})
        if len(added) > 20:
            changes.append({"category": "product", "kind": "new_product", "summary": f"...and {len(added) - 20} more new products", "page_url": None, "old": None, "new": len(added) - 20})
        for url in removed[:20]:
            snap = (old_pages.get(url) or {}).get("snapshot") or {}
            changes.append({"category": "product", "kind": "removed_product", "summary": f"Product removed: {_label(url, snap)}", "page_url": url, "old": None, "new": None})
        if len(removed) > 20:
            changes.append({"category": "product", "kind": "removed_product", "summary": f"...and {len(removed) - 20} more products removed", "page_url": None, "old": len(removed) - 20, "new": None})

    for url, new in new_pages.items():
        snap = new["snapshot"]
        old = old_pages.get(url)
        if old is None:
            continue
        before = old["snapshot"]
        label = _label(url, snap)
        if new["kind"] == "product":
            p0, p1 = before.get("price"), snap.get("price")
            if p0 is not None and p1 is not None and abs(p1 - p0) >= 0.01:
                pct = (p1 - p0) / p0 * 100 if p0 else 0
                kind = "price_drop" if p1 < p0 else "price_rise"
                word = "dropped" if p1 < p0 else "raised"
                summary = (
                    f"{label}: price {word} from {_money(p0, before.get('currency'))} "
                    f"to {_money(p1, snap.get('currency'))} ({pct:+.0f}%)"
                )
                changes.append({"category": "price", "kind": kind, "summary": summary, "page_url": url, "old": p0, "new": p1})
            a0, a1 = before.get("availability"), snap.get("availability")
            if a0 and a1 and a0 != a1:
                changes.append({"category": "product", "kind": "stock_change", "summary": f"{label}: now {a1} (was {a0})", "page_url": url, "old": a0, "new": a1})
            if before.get("name") and snap.get("name") and before["name"] != snap["name"]:
                changes.append({"category": "product", "kind": "renamed", "summary": f'Product renamed from "{before["name"]}" to "{snap["name"]}"', "page_url": url, "old": before["name"], "new": snap["name"]})

        where = "Home page" if new["kind"] == "home" else label
        for field, nice in (("title", "page title"), ("meta_description", "meta description"), ("h1", "main heading")):
            if (before.get(field) or "") != (snap.get(field) or "") and (before.get(field) or snap.get(field)):
                category = "seo" if field != "h1" else "page"
                changes.append({
                    "category": category,
                    "kind": f"{field}_changed",
                    "summary": f'{where}: {nice} changed to "{snap.get(field) or "(empty)"}"',
                    "page_url": url,
                    "old": before.get(field),
                    "new": snap.get(field),
                })
        if before.get("noindex") != snap.get("noindex"):
            state = "hidden from Google (noindex)" if snap.get("noindex") else "visible to Google again"
            changes.append({"category": "seo", "kind": "noindex_changed", "summary": f"{where}: now {state}", "page_url": url, "old": before.get("noindex"), "new": snap.get("noindex")})

    return changes
