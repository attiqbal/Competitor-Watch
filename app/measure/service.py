"""Collect every measurement a user has connected, save it as a snapshot, and build the page's view."""

from __future__ import annotations

import logging

from app import crawler, db
from app.fixes import engine as fix_engine, shopify, store as fix_store
from app.measure import bing, citations, google, shopify_ai, store

log = logging.getLogger(__name__)


def your_domain(user) -> str | None:
    if user["store_url"]:
        return crawler.domain_of(user["store_url"])
    for row in db.list_reports(user["id"]):
        if row["status"] == "done":
            data = (db.get_report(row["token"]) or {}).get("data") or {}
            if data.get("domain"):
                return data["domain"]
    return None


# ---------------- Google token ----------------

def google_token(user_id: int) -> str:
    conn = store.connection(user_id, "google")
    if not conn or not conn.get("secret"):
        raise google.GoogleError("Search Console isn't connected.")
    if conn.get("access_token") and not shopify.token_expired(conn.get("access_expires_at")):
        return conn["access_token"]
    fresh = google.refresh(conn["secret"])
    store.update_access(user_id, "google", fresh["access_token"], fresh["expires_at"])
    return fresh["access_token"]


# ---------------- collectors ----------------

def collect_shopify(user) -> dict | None:
    conn = fix_store.connection_for(user["id"])
    if not conn:
        return None
    try:
        with fix_engine.admin_for(conn) as admin:
            data = shopify_ai.collect(admin, conn.get("scopes"))
    except shopify.ShopifyError as exc:
        log.info("measure.shopify user=%s failed: %s", user["id"], exc)
        return {"error": str(exc)}
    data["shop"] = conn["shop"]
    store.add_snapshot(user["id"], "shopify_ai", data)
    return data


def collect_google(user) -> dict | None:
    conn = store.connection(user["id"], "google")
    if not conn:
        return None
    if not conn.get("site"):
        return {"error": "Pick which Search Console property to use."}
    try:
        data = google.collect(google_token(user["id"]), conn["site"])
    except google.GoogleError as exc:
        store.set_error(user["id"], "google", str(exc))
        return {"error": str(exc)}
    store.set_error(user["id"], "google", None)
    store.add_snapshot(user["id"], "gsc", data)
    return data


def collect_bing(user) -> dict | None:
    conn = store.connection(user["id"], "bing")
    if not conn or not conn.get("secret") or not conn.get("site"):
        return None
    try:
        data = bing.summarise_queries(bing.query_stats(conn["site"], conn["secret"]))
    except (bing.BingError, ValueError) as exc:
        store.set_error(user["id"], "bing", str(exc))
        return {"error": str(exc)}
    data["site"] = conn["site"]
    store.set_error(user["id"], "bing", None)
    store.add_snapshot(user["id"], "bing_queries", data)
    return data


def refresh_all(user) -> dict:
    out = {}
    for name, fn in (("shopify", collect_shopify), ("google", collect_google), ("bing", collect_bing)):
        try:
            out[name] = fn(user)
        except Exception as exc:  # noqa: BLE001 - one source failing must not stop the others
            log.exception("measure.%s user=%s crashed", name, user["id"])
            out[name] = {"error": f"Something went wrong reading this ({type(exc).__name__})."}
    return out


# ---------------- view ----------------

def _with_prev(user_id: int, kind: str) -> tuple[dict | None, dict | None]:
    rows = store.snapshots(user_id, kind, limit=12)
    if not rows:
        return None, None
    history = [{"date": r["taken_at"][:10], "data": r["data"]} for r in reversed(rows)]
    return {"taken_at": rows[0]["taken_at"], **rows[0]["data"]}, {"history": history}


def change_pct(now: float | int | None, before: float | int | None) -> int | None:
    if now is None or not before:
        return None
    return round(100 * (now - before) / before)


def view(user) -> dict:
    uid = user["id"]
    shop_conn = fix_store.connection_for(uid)
    shop, shop_hist = _with_prev(uid, "shopify_ai")
    gsc, gsc_hist = _with_prev(uid, "gsc")
    bq, _ = _with_prev(uid, "bing_queries")
    bai = store.latest(uid, "bing_ai")
    g_conn = store.connection(uid, "google")
    b_conn = store.connection(uid, "bing")
    ai_visits_trend = [{"date": h["date"], "ai": (h["data"].get("sessions") or {}).get("ai", 0),
                        "share": (h["data"].get("sessions") or {}).get("ai_share_pct", 0)}
                       for h in (shop_hist or {}).get("history", []) if h["data"].get("sessions")]
    gsc_trend = [{"date": h["date"], "clicks": h["data"]["totals"]["clicks"], "impressions": h["data"]["totals"]["impressions"]}
                 for h in (gsc_hist or {}).get("history", []) if h["data"].get("totals")]
    return {
        "domain": your_domain(user),
        "shopify": {
            "connected": bool(shop_conn), "shop": shop_conn["shop"] if shop_conn else None,
            "missing_scopes": shopify_ai.missing_scopes(shop_conn.get("scopes")) if shop_conn else [],
            "latest": shop, "visits_trend": ai_visits_trend,
        },
        "citations": citations.trend(uid),
        "google": {
            "enabled": google.enabled(), "connected": bool(g_conn), "site": (g_conn or {}).get("site"),
            "sites": (g_conn or {}).get("sites") or [], "error": (g_conn or {}).get("last_error"),
            "latest": gsc, "trend": gsc_trend,
            "click_change": change_pct((gsc or {}).get("totals", {}).get("clicks"), (gsc or {}).get("previous", {}).get("clicks")),
            "impr_change": change_pct((gsc or {}).get("totals", {}).get("impressions"), (gsc or {}).get("previous", {}).get("impressions")),
        },
        "bing": {
            "connected": bool(b_conn), "site": (b_conn or {}).get("site"), "error": (b_conn or {}).get("last_error"),
            "latest": bq, "ai": ({"taken_at": bai["taken_at"], **bai["data"]} if bai else None),
            "click_change": change_pct((bq or {}).get("totals", {}).get("clicks"), (bq or {}).get("previous", {}).get("clicks")),
        },
    }
