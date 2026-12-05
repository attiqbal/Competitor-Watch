"""Find fixable problems in a connected Shopify store, draft the fixes, apply the approved ones, undo.

The safety rules, in order:
1. Nothing is written to a store until the owner approves that fix (status draft -> approved).
2. Each fix stores the live values it replaces ("before") and what it writes ("after").
3. Just before writing, we read the live value again. If the owner changed it in Shopify since we
   drafted the fix, we don't overwrite it: the fix becomes "stale" and needs a fresh scan.
4. Undo writes "before" back, but only if the live value is still what we wrote. If someone has
   edited it since, we leave their edit alone and say so.
"""

from __future__ import annotations

import logging
import re
from collections import Counter

import httpx

from app import config, tasks
from app.fixes import drafts, shopify, store

log = logging.getLogger(__name__)

# How much one scan drafts, so a big store gets a reviewable batch rather than hundreds at once.
MAX_PRODUCT_LISTINGS = 60
MAX_COLLECTIONS = 30
MAX_IMAGES = 100

KIND_LABELS = {
    "home_seo": "Home page search listing",
    "product_seo": "Product search listing",
    "collection_seo": "Collection search listing",
    "collection_intro": "Collection intro text",
    "image_alt": "Image alt text",
    "product_schema": "Product data for Google (structured data)",
}
KIND_ORDER = list(KIND_LABELS)


class FixError(RuntimeError):
    pass


# ---------------- connection ----------------

def admin_for(conn: dict, client: httpx.Client | None = None) -> shopify.Admin:
    """A GraphQL client with a fresh token (refreshes the expiring token when it's nearly out)."""
    if shopify.token_expired(conn.get("access_expires_at")):
        if not conn.get("refresh_token") or shopify.token_expired(conn.get("refresh_expires_at"), 0):
            raise shopify.NeedsReconnect("Your Shopify connection has expired. Please connect the store again.")
        tokens = shopify.refresh(conn["shop"], conn["refresh_token"], client=client)
        store.update_tokens(conn["shop"], tokens)
        conn.update(tokens)
    return shopify.Admin(conn["shop"], conn["access_token"], client=client)


# ---------------- scan ----------------

def _words(html_text: str | None) -> int:
    return len(drafts.clean(html_text).split())


def _listing_problems(title: str, seo_title: str, seo_desc: str, fallback_desc: str, shop_name: str) -> tuple[list[str], list[str]]:
    """Which fields need a new draft, and why (plain words)."""
    fields, why = [], []
    shown = drafts.effective_title(seo_title or title, shop_name)
    if len(shown) > drafts.TITLE_MAX:
        fields.append("title")
        why.append(f"Its search title is {len(shown)} characters once your theme adds the shop name, so Google usually cuts it off.")
    elif len(seo_title or title) < drafts.TITLE_MIN:
        fields.append("title")
        why.append("Its search title is very short and doesn't tell Google much.")
    if not seo_desc:
        fields.append("description")
        why.append("It has no meta description, so Google picks text from the page itself"
                   + (" (here, the first lines of the description)." if fallback_desc else ", often badly."))
    elif len(seo_desc) > drafts.DESC_MAX or len(seo_desc) < 50:
        fields.append("description")
        why.append(f"Its meta description is {len(seo_desc)} characters; Google usually shows 70-155.")
    return fields, why


def _price_text(p: dict) -> str | None:
    rng = p.get("priceRangeV2") or {}
    lo, hi = rng.get("minVariantPrice") or {}, rng.get("maxVariantPrice") or {}
    low = drafts.money(lo.get("amount"), lo.get("currencyCode"))
    if not low or lo.get("amount") == hi.get("amount"):
        return low
    return f"{low} to {drafts.money(hi.get('amount'), hi.get('currencyCode'))}"


def plan_fixes(shop: dict, products: list[dict], collections: list[dict], *, facts: str = "", skip: set | None = None,
               schema_on_site: bool | None = None) -> list[dict]:
    """Work out every fix worth drafting, with its new text. Pure: no network except the AI writer."""
    skip = skip or set()
    name = shop.get("name") or ""
    fixes: list[dict] = []

    # --- home page listing ---
    home_title = ((shop.get("titleTag") or {}).get("value") or "").strip()
    home_desc = ((shop.get("descriptionTag") or {}).get("value") or "").strip()
    types = [t for t, _ in Counter(p.get("productType") for p in products if p.get("productType")).most_common(4)]
    brands = [b for b, _ in Counter(p.get("vendor") for p in products if p.get("vendor") and p.get("vendor") != name).most_common(4)]
    if ("home_seo", shop["id"]) not in skip:
        fields, why = [], []
        shown = home_title or name
        if not home_title or len(shown) < drafts.TITLE_MIN or len(shown) > drafts.TITLE_MAX:
            fields.append("title")
            why.append("Your home page has no search title of its own, so Google shows just the shop name."
                       if not home_title else f"Your home page search title is {len(shown)} characters.")
        if not home_desc or not (50 <= len(home_desc) <= drafts.DESC_MAX):
            fields.append("description")
            why.append("Your home page has no meta description." if not home_desc else f"Your home page meta description is {len(home_desc)} characters.")
        if fields:
            summary = drafts.clean(f"{drafts._and([t for t in types[:3]])} from {drafts._and(brands[:3])}" if types and brands else "")
            item = {"id": "home", "kind": "home", "name": name, "type": ", ".join(types), "brands": brands,
                    "description": summary, "product_names": [p["title"] for p in products[:5]]}
            d = drafts.write_listings([item], name, facts)["home"]
            title = d["title"]
            if name and name.lower() not in title.lower() and len(f"{title} | {name}") <= drafts.TITLE_MAX:
                title = f"{title} | {name}"
            if d["by"] == "rules" and summary:
                title = drafts.fit(f"{summary.title() if summary.islower() else summary} | {name}", drafts.TITLE_MAX)
            fixes.append(_fix("home_seo", shop["id"], f"Home page of {name}", (shop.get("primaryDomain") or {}).get("url"),
                              why, "CNT-05" if "description" in fields else "CNT-02",
                              {"title": home_title, "description": home_desc},
                              {k: v for k, v in (("title", title), ("description", d["description"])) if k in fields}, d["by"]))

    # --- product listings ---
    items, meta = [], {}
    for p in products:
        if ("product_seo", p["id"]) in skip or len(items) >= MAX_PRODUCT_LISTINGS:
            continue
        seo = p.get("seo") or {}
        fields, why = _listing_problems(p["title"], seo.get("title") or "", seo.get("description") or "", p.get("description") or "", name)
        if not fields:
            continue
        items.append({"id": p["id"], "kind": "product", "name": p["title"], "vendor": p.get("vendor"), "type": p.get("productType"),
                      "price_text": _price_text(p), "description": (p.get("description") or "")[:600]})
        meta[p["id"]] = (p, fields, why, seo)
    if items:
        written = drafts.write_listings(items, name, facts)
        for pid, (p, fields, why, seo) in meta.items():
            d = written[pid]
            fixes.append(_fix("product_seo", pid, f"Product: {p['title']}", p.get("onlineStoreUrl"), why,
                              "CNT-05" if "description" in fields else "CNT-02",
                              {"title": seo.get("title") or "", "description": seo.get("description") or ""},
                              {k: d[k] for k in fields}, d["by"]))

    # --- collections: listing + intro ---
    c_items, c_meta, i_items = [], {}, []
    for c in collections[:MAX_COLLECTIONS]:
        prods = (c.get("products") or {}).get("nodes") or []
        if not prods:
            continue  # an empty collection isn't worth a listing
        base = {"id": c["id"], "kind": "collection", "name": c["title"],
                "product_names": [p["title"] for p in prods][:6],
                "brands": [b for b, _ in Counter(p.get("vendor") for p in prods if p.get("vendor") and p.get("vendor") != name).most_common(4)],
                "types": [t for t, _ in Counter(p.get("productType") for p in prods if p.get("productType")).most_common(4)],
                "count": ((c.get("productsCount") or {}).get("count"))}
        seo = c.get("seo") or {}
        if ("collection_seo", c["id"]) not in skip:
            fields, why = _listing_problems(c["title"], seo.get("title") or "", seo.get("description") or "", c.get("description") or "", name)
            if fields:
                c_items.append({**base, "description": (c.get("description") or "")[:400]})  # types/brands feed short titles
                c_meta[c["id"]] = (c, fields, why, seo)
        if ("collection_intro", c["id"]) not in skip and _words(c.get("descriptionHtml")) < 30:
            i_items.append(base | {"_c": c})
    if c_items:
        written = drafts.write_listings(c_items, name, facts)
        for cid, (c, fields, why, seo) in c_meta.items():
            d = written[cid]
            fixes.append(_fix("collection_seo", cid, f"Collection: {c['title']}", None, why,
                              "CNT-05" if "description" in fields else "CNT-02",
                              {"title": seo.get("title") or "", "description": seo.get("description") or ""},
                              {k: d[k] for k in fields}, d["by"]))
    if i_items:
        written = drafts.write_intros([{k: v for k, v in it.items() if k != "_c"} for it in i_items], name, facts)
        for it in i_items:
            c = it["_c"]
            n = _words(c.get("descriptionHtml"))
            why = ["The collection page has no intro text, so Google has little to go on beyond product names."
                   if n == 0 else f"The collection intro is only {n} words; 50-150 helps it rank."]
            d = written[c["id"]]
            fixes.append(_fix("collection_intro", c["id"], f"Collection: {c['title']}", None, why, "CNT-09",
                              {"description_html": c.get("descriptionHtml") or ""}, {"description_html": d["html"]}, d["by"]))

    # --- image alt text ---
    a_items, a_meta = [], {}
    for p in products:
        for pos, m in enumerate(((p.get("media") or {}).get("nodes") or []), start=1):
            if not m or "id" not in m or len(a_items) >= MAX_IMAGES:
                continue
            if (m.get("alt") or "").strip() or ("image_alt", m["id"]) in skip:
                continue
            url = (m.get("image") or {}).get("url")
            a_items.append({"id": m["id"], "name": p["title"], "position": pos, "image_url": url})
            a_meta[m["id"]] = (p, pos, url)
    if a_items:
        written = drafts.write_alts(a_items)
        for mid, (p, pos, url) in a_meta.items():
            d = written[mid]
            fixes.append(_fix("image_alt", mid, f"Image {pos} of {p['title']}", p.get("onlineStoreUrl"),
                              ["This product image has no alt text, so blind shoppers and Google Images can't tell what it shows."],
                              "IMG-01", {"alt": ""}, {"alt": d["alt"]}, d["by"], image=url))

    # --- Product structured data (theme app extension) ---
    if schema_on_site is not True and ("product_schema", shop["id"]) not in skip and products:
        why = ("We couldn't find Product data (JSON-LD) on your product pages, so Google can't show price, stock or ratings "
               "next to them." if schema_on_site is False else
               "We couldn't read a live product page to check, so switch this on only if your theme doesn't already add Product data "
               "(your report's SEO section says).")
        fixes.append(_fix("product_schema", shop["id"], "All product pages", None, [why], "ECO-01",
                          {"enabled": False}, {"enabled": True}, "rules"))
    return fixes


def _fix(kind, target_id, label, url, why, rule, before, after, by, image=None) -> dict:
    f = {"kind": kind, "target_id": target_id, "target_label": label[:200], "target_url": url, "reason": " ".join(why),
         "rule": rule, "before": before, "after": after, "drafted_by": by}
    if image:
        f["after"] = {**after, "_image": image}
    return f


def check_schema_on_site(conn: dict, products: list[dict], client: httpx.Client | None = None) -> bool | None:
    """Look at one live product page for Product JSON-LD. None if we couldn't read it."""
    from app.seo.facts import extract

    url = next((p.get("onlineStoreUrl") for p in products if p.get("onlineStoreUrl")), None)
    if not url:
        return None
    c = client or httpx.Client(timeout=20, follow_redirects=True, headers={"User-Agent": config.USER_AGENT})
    try:
        r = c.get(url)
        if r.status_code != 200:
            return None
        return bool(extract(url, str(r.url), 200, r.text, dict(r.headers)).products)
    except httpx.HTTPError:
        return None
    finally:
        if client is None:
            c.close()


def scan(user_id: int, client: httpx.Client | None = None, site_client: httpx.Client | None = None) -> dict:
    """Read the store, draft fixes, save them as drafts. Returns counts by kind."""
    conn = store.connection_for(user_id)
    if conn is None:
        raise FixError("No Shopify store is connected.")
    store.set_scan(conn["shop"], "running")
    try:
        with admin_for(conn, client) as admin:
            shop = shopify.read_shop(admin)
            products = shopify.read_products(admin)
            collections = shopify.read_collections(admin)
        on_site = check_schema_on_site(conn, products, site_client)
        if conn.get("schema_checked") == "yes":
            on_site = True
        store.set_schema_checked(conn["shop"], {True: "yes", False: "no", None: "unknown"}[on_site])
        skip = store.open_targets(user_id)
        planned = plan_fixes(shop, products, collections, facts=conn.get("store_facts") or "", skip=skip, schema_on_site=on_site)
        added = Counter()
        for f in planned:
            if store.add_fix(user_id, conn["shop"], f):
                added[f["kind"]] += 1
        store.set_scan(conn["shop"], "done")
        log.info("fixes.scan shop=%s added=%s", conn["shop"], dict(added))
        return dict(added)
    except Exception as exc:
        store.set_scan(conn["shop"], "failed", str(exc)[:300])
        raise


@tasks.handler("fixes_scan")
def _scan_job(payload: dict) -> None:
    try:
        scan(payload["user_id"])
    except (shopify.ShopifyError, FixError) as exc:
        log.warning("fixes.scan failed user=%s: %s", payload["user_id"], exc)  # shown on the page; no retry


# ---------------- apply / undo ----------------

def _norm(v) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()


def live_values(admin: shopify.Admin, fix: dict) -> dict:
    kind = fix["kind"]
    if kind == "home_seo":
        s = shopify.read_shop(admin)
        return {"title": (s.get("titleTag") or {}).get("value") or "", "description": (s.get("descriptionTag") or {}).get("value") or ""}
    node = shopify.read_node(admin, fix["target_id"])
    if node is None:
        raise FixError("This item no longer exists in Shopify.")
    if kind in ("product_seo", "collection_seo"):
        seo = node.get("seo") or {}
        return {"title": seo.get("title") or "", "description": seo.get("description") or ""}
    if kind == "collection_intro":
        return {"description_html": node.get("descriptionHtml") or ""}
    if kind == "image_alt":
        return {"alt": node.get("alt") or ""}
    raise FixError(f"Unknown fix type {kind}")


def _write(admin: shopify.Admin, fix: dict, values: dict) -> None:
    kind, gid = fix["kind"], fix["target_id"]
    if kind == "product_seo":
        shopify.set_product_seo(admin, gid, values.get("title"), values.get("description"))
    elif kind == "collection_seo":
        shopify.update_collection(admin, gid, title=values.get("title"), description=values.get("description"))
    elif kind == "collection_intro":
        shopify.update_collection(admin, gid, description_html=values["description_html"])
    elif kind == "image_alt":
        shopify.set_image_alt(admin, gid, values["alt"])
    elif kind == "home_seo":
        shopify.set_home_seo(admin, gid, values.get("title"), values.get("description"))
    else:
        raise FixError(f"{KIND_LABELS.get(kind, kind)} can't be applied through the API.")


def fields_of(fix: dict) -> list[str]:
    return [k for k in fix["after"] if not k.startswith("_")]


def apply_one(admin: shopify.Admin, fix: dict) -> str:
    """Apply one claimed fix. Returns the new status."""
    keys = fields_of(fix)
    live = live_values(admin, fix)
    changed = [k for k in keys if _norm(live.get(k)) != _norm(fix["before"].get(k))]
    if changed:
        store.set_status(fix["id"], "stale", error="Changed in Shopify since we drafted this, so we left it alone. Scan again for a fresh draft.")
        return "stale"
    _write(admin, fix, {k: fix["after"][k] for k in keys})
    store.set_status(fix["id"], "applied", stamp="applied_at")
    return "applied"


def apply(user_id: int, fix_ids: list[int], client: httpx.Client | None = None) -> Counter:
    conn = store.connection_for(user_id)
    if conn is None:
        raise FixError("No Shopify store is connected.")
    result: Counter = Counter()
    with admin_for(conn, client) as admin:
        for fid in fix_ids:
            fix = store.get_fix(user_id, fid)
            if not fix or fix["shop"] != conn["shop"] or not store.claim_for_apply(fid):
                continue
            try:
                result[apply_one(admin, fix)] += 1
            except shopify.NeedsReconnect:
                store.set_status(fid, "approved")
                raise
            except (shopify.ShopifyError, FixError) as exc:
                store.set_status(fid, "failed", error=str(exc)[:300])
                result["failed"] += 1
    log.info("fixes.apply user=%s result=%s", user_id, dict(result))
    return result


@tasks.handler("fixes_apply")
def _apply_job(payload: dict) -> None:
    try:
        apply(payload["user_id"], payload["fix_ids"])
    except shopify.NeedsReconnect as exc:
        log.warning("fixes.apply needs reconnect user=%s: %s", payload["user_id"], exc)


def revert(user_id: int, fix_id: int, client: httpx.Client | None = None) -> str:
    """Undo an applied fix. Returns 'reverted', or 'conflict' when it was edited after we applied it."""
    fix = store.get_fix(user_id, fix_id)
    if not fix or fix["status"] != "applied":
        raise FixError("Only applied fixes can be undone.")
    if fix["kind"] == "product_schema":
        store.set_status(fix_id, "reverted", stamp="reverted_at")
        return "reverted"
    conn = store.connection_for(user_id)
    if conn is None or conn["shop"] != fix["shop"]:
        raise FixError("Connect this Shopify store again to undo changes in it.")
    keys = fields_of(fix)
    with admin_for(conn, client) as admin:
        live = live_values(admin, fix)
        if any(_norm(live.get(k)) != _norm(fix["after"].get(k)) for k in keys):
            store.set_status(fix_id, "applied", error="Edited in Shopify after we applied it, so we didn't undo it (that would lose the newer edit).")
            return "conflict"
        _write(admin, fix, {k: fix["before"].get(k, "") for k in keys})
    store.set_status(fix_id, "reverted", stamp="reverted_at")
    return "reverted"


def confirm_schema(user_id: int, fix_id: int, client: httpx.Client | None = None) -> str:
    """The owner says they switched the app embed on. Check a live product page if we can.
    Returns 'seen' (Product data found), 'not_seen', or 'unknown' (couldn't read the page)."""
    fix = store.get_fix(user_id, fix_id)
    conn = store.connection_for(user_id)
    if not fix or fix["kind"] != "product_schema" or conn is None:
        raise FixError("Nothing to confirm.")
    with admin_for(conn, None) as admin:
        products = shopify.read_products(admin, limit=1)
    seen = check_schema_on_site(conn, products, client)
    if seen is False:
        store.set_status(fix_id, "approved", error="We still can't see Product data on a product page. Did you press Save in the theme editor?")
        return "not_seen"
    store.set_status(fix_id, "applied", stamp="applied_at",
                     error=None if seen else "We couldn't read a live product page to double-check; your report's next run will.")
    if seen:
        store.set_schema_checked(conn["shop"], "yes")
    return "seen" if seen else "unknown"
