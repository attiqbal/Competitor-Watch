"""Pages and endpoints for one-click fixes.

/fixes                      the fixes page: connect Shopify, review drafts, apply, undo; paste-ready fixes; done-for-you
/shopify/install, /callback connect a store (OAuth)
/shopify/webhooks/...       app uninstalled + Shopify's required privacy webhooks (HMAC-checked)
"""

from __future__ import annotations

import html
import json
import logging
from collections import defaultdict

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from app import config, emailer, plans, security, tasks
from app.fixes import drafts, engine, paste, shopify, store
from app.web import current_user, flash, message, render, require_user

log = logging.getLogger(__name__)
router = APIRouter()


def _back(anchor: str = "") -> RedirectResponse:
    return RedirectResponse(f"/fixes{anchor}", status_code=303)


def _ids(raw: list[str]) -> list[int]:
    return [int(x) for x in raw if str(x).isdigit()]


# ---------------- the page ----------------

@router.get("/fixes")
def fixes_page(request: Request, url: str = ""):
    user = require_user(request)
    plan = plans.for_user(user)
    conn = store.connection_for(user["id"])
    all_fixes = store.list_fixes(user["id"]) if conn or plan.auto_fix else []
    groups: dict[str, list[dict]] = defaultdict(list)
    done, problems = [], []
    for f in all_fixes:
        f["fields"] = engine.fields_of(f)
        if f["status"] in ("draft", "approved", "applying"):
            groups[f["kind"]].append(f)
        elif f["status"] == "applied":
            done.append(f)
        elif f["status"] in ("failed", "stale"):
            problems.append(f)
    ordered = [(k, engine.KIND_LABELS[k], groups[k]) for k in engine.KIND_ORDER if groups.get(k)]
    busy = bool(conn and conn.get("scan_status") in ("queued", "running")) or any(f["status"] == "applying" for f in all_fixes)
    return render(
        request, "fixes.html",
        conn=conn, groups=ordered, done=list(reversed(done))[:100], problems=problems[-30:], busy=busy,
        shopify_on=shopify.enabled(), can_auto=plan.auto_fix,
        embed_url=shopify.embed_activation_url(conn["shop"]) if conn and shopify.enabled() else None,
        pending_shop=request.session.get("pending_shop", ""), paste_url=url or (user["store_url"] or ""),
        limits={"title": drafts.TITLE_MAX, "desc": drafts.DESC_MAX, "alt": drafts.ALT_MAX},
        requests=store.list_requests(user["id"], limit=5),
    )


# ---------------- connect Shopify ----------------

@router.get("/shopify/install")
def shopify_install(request: Request, shop: str = ""):
    """Start connecting. Also the app's URL in Shopify, so installs from Shopify land here with ?shop=."""
    domain = shopify.clean_shop(shop)
    params = dict(request.query_params)
    if domain and "hmac" in params and shopify.enabled() and shopify.valid_callback_hmac(params):
        request.session["pending_shop"] = domain
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    if not shopify.enabled():
        return message(request, "Shopify connect isn't switched on yet",
                       "The Shopify app keys aren't set on this server. You can still use the ready-to-paste fixes.",
                       link="/fixes", status_code=503)
    if not plans.for_user(user).auto_fix:
        return message(request, "One-click fixes are on the Growth plan",
                       "Connecting a Shopify store and applying fixes for you comes with Growth (£49/month) and Agency. "
                       "Ready-to-paste fixes stay free on every plan.", link="/pricing", link_text="See plans")
    if not domain:
        flash(request, "Type your store's myshopify.com address, for example my-store.myshopify.com.")
        return _back("#connect")
    if not security.allow("shopify_connect", str(user["id"])):
        return message(request, "Too many tries", "Please wait a few minutes and try again.", link="/fixes", status_code=429)
    state = shopify.new_state()
    request.session["shopify_state"] = state
    request.session["shopify_shop"] = domain
    return RedirectResponse(shopify.install_url(domain, state), status_code=303)


@router.post("/fixes/connect")
def connect(request: Request, shop: str = Form("")):
    return RedirectResponse(f"/shopify/install?shop={shop.strip()[:120]}", status_code=303)


@router.get("/shopify/callback")
def shopify_callback(request: Request):
    user = require_user(request)
    params = dict(request.query_params)
    shop = shopify.clean_shop(params.get("shop", ""))
    expected_state = request.session.pop("shopify_state", None)
    expected_shop = request.session.pop("shopify_shop", None)
    if (not shopify.enabled() or not shop or shop != expected_shop or not expected_state
            or params.get("state") != expected_state or not shopify.valid_callback_hmac(params) or not params.get("code")):
        log.warning("shopify.callback rejected user=%s shop=%s", user["id"], shop)
        return message(request, "We couldn't connect that store",
                       "The answer from Shopify didn't check out (it may have expired). Please start again from the fixes page.",
                       link="/fixes", status_code=400, icon_name="alert")
    try:
        tokens = shopify.exchange_code(shop, params["code"])
        with shopify.Admin(shop, tokens["access_token"]) as admin:
            info = shopify.read_shop(admin)
    except shopify.ShopifyError as exc:
        return message(request, "Shopify didn't let us connect", str(exc), link="/fixes", status_code=502, icon_name="alert")
    store.save_connection(user["id"], shop, tokens, info)
    request.session.pop("pending_shop", None)
    store.set_scan(shop, "queued")
    tasks.enqueue("fixes_scan", {"user_id": user["id"]}, dedupe_key=f"fixes_scan:{user['id']}", priority=5)
    log.info("shopify.connected user=%s shop=%s scopes=%s", user["id"], shop, tokens.get("scopes"))
    flash(request, f"Connected {info.get('name') or shop}. We're reading your store and drafting fixes now; nothing changes until you approve it.")
    return _back()


@router.post("/fixes/disconnect")
def disconnect(request: Request):
    user = require_user(request)
    conn = store.connection_for(user["id"])
    if conn:
        store.forget_shop(conn["shop"])
        flash(request, "Disconnected. To remove the app completely, also uninstall it in Shopify (Settings > Apps).")
    return _back()


# ---------------- scan, edit, approve, apply, undo ----------------

def _need_conn(request: Request):
    user = require_user(request)
    conn = store.connection_for(user["id"])
    if conn is None or not plans.for_user(user).auto_fix:
        return user, None
    return user, conn


@router.post("/fixes/scan")
def scan(request: Request):
    user, conn = _need_conn(request)
    if conn:
        store.set_scan(conn["shop"], "queued")
        tasks.enqueue("fixes_scan", {"user_id": user["id"]}, dedupe_key=f"fixes_scan:{user['id']}", priority=5)
        flash(request, "Scanning your store for new fixes.")
    return _back()


@router.post("/fixes/facts")
def save_facts(request: Request, facts: str = Form("")):
    user = require_user(request)
    store.set_store_facts(user["id"], facts)
    flash(request, "Saved. New drafts will use these facts; scan again to redraft.")
    return _back("#facts")


@router.post("/fixes/{fix_id}/edit")
def edit(request: Request, fix_id: int, title: str = Form(None), description: str = Form(None), alt: str = Form(None),
         description_html: str = Form(None)):
    user = require_user(request)
    fix = store.get_fix(user["id"], fix_id)
    if not fix or fix["status"] not in ("draft", "approved"):
        return _back()
    sent = {"title": title, "description": description, "alt": alt, "description_html": description_html}
    after = dict(fix["after"])
    for key in engine.fields_of(fix):
        if sent.get(key) is not None:
            value = sent[key].strip()
            if key == "description_html" and value and "<" not in value:
                value = "".join(f"<p>{html.escape(p.strip(), quote=False)}</p>" for p in value.split("\n\n") if p.strip())
            after[key] = value
    store.edit_after(user["id"], fix_id, after)
    flash(request, "Draft updated.")
    return _back(f"#fix-{fix_id}")


@router.post("/fixes/bulk")
def bulk(request: Request, action: str = Form(""), ids: list[str] = Form([])):
    user, conn = _need_conn(request)
    chosen = [f for f in (store.get_fix(user["id"], i) for i in _ids(ids)) if f and f["status"] in ("draft", "approved")]
    if not chosen:
        flash(request, "Tick at least one fix first.")
        return _back()
    if action == "dismiss":
        for f in chosen:
            store.set_status(f["id"], "dismissed")
        flash(request, f"Dismissed {len(chosen)} fix{'es' if len(chosen) != 1 else ''}.")
        return _back()
    if conn is None:
        flash(request, "Connect your Shopify store first.")
        return _back()
    to_apply = [f for f in chosen if f["kind"] != "product_schema"]
    for f in to_apply:
        store.set_status(f["id"], "approved", stamp="approved_at")
    if action == "apply" and to_apply:
        tasks.enqueue("fixes_apply", {"user_id": user["id"], "fix_ids": [f["id"] for f in to_apply]}, priority=5)
        flash(request, f"Applying {len(to_apply)} approved fix{'es' if len(to_apply) != 1 else ''} to your store. You can undo any of them below.")
    else:
        flash(request, f"Approved {len(to_apply)}. Press 'Apply approved' when you're ready.")
    return _back()


@router.post("/fixes/apply-approved")
def apply_approved(request: Request):
    user, conn = _need_conn(request)
    ids = [f["id"] for f in store.list_fixes(user["id"], ("approved",)) if f["kind"] != "product_schema"]
    if conn and ids:
        tasks.enqueue("fixes_apply", {"user_id": user["id"], "fix_ids": ids}, priority=5)
        flash(request, f"Applying {len(ids)} approved fix{'es' if len(ids) != 1 else ''}.")
    return _back()


@router.post("/fixes/{fix_id}/undo")
def undo(request: Request, fix_id: int):
    user = require_user(request)
    try:
        result = engine.revert(user["id"], fix_id)
    except (engine.FixError, shopify.ShopifyError) as exc:
        flash(request, f"Couldn't undo: {exc}")
        return _back("#applied")
    flash(request, "Undone: the old value is back." if result == "reverted"
          else "Not undone: it was edited in Shopify after we applied it, and we won't overwrite that edit.")
    return _back("#applied")


@router.get("/fixes/{fix_id}/switch-on")
def schema_switch_on(request: Request, fix_id: int):
    """Open the theme editor with our Product data embed switched on; the owner presses Save there."""
    user, conn = _need_conn(request)
    fix = store.get_fix(user["id"], fix_id)
    if not conn or not fix or fix["kind"] != "product_schema":
        return _back()
    store.set_status(fix_id, "approved", stamp="approved_at")
    return RedirectResponse(shopify.embed_activation_url(conn["shop"]), status_code=303)


@router.post("/fixes/{fix_id}/switched-on")
def schema_confirm(request: Request, fix_id: int):
    user = require_user(request)
    try:
        result = engine.confirm_schema(user["id"], fix_id)
    except (engine.FixError, shopify.ShopifyError) as exc:
        flash(request, str(exc))
        return _back()
    flash(request, {"seen": "Done: Product data is now on your product pages.",
                    "not_seen": "We can't see Product data yet. Check you pressed Save in the theme editor, then try again.",
                    "unknown": "Marked as done. We couldn't read a live product page to double-check; your next report will."}[result])
    return _back()


# ---------------- paste-ready fixes ----------------

@router.get("/fixes/paste")
def paste_fixes(request: Request, url: str = ""):
    user = require_user(request)
    if not url.strip():
        return _back("#paste")
    if not security.allow("paste_fix_ip", security.client_ip(request)):
        return message(request, "Too many checks", "Please try again in a little while.", link="/fixes", status_code=429)
    from app import crawler

    try:
        target = crawler.normalise_url(url)
    except ValueError as exc:
        flash(request, f"{exc}")
        return _back("#paste")
    conn = store.connection_for(user["id"])
    result = paste.for_url(target, (conn or {}).get("store_facts") or "")
    return render(request, "fixes_paste.html", result=result, target=target)


# ---------------- done for you ----------------

@router.post("/fixes/request")
def done_for_you(request: Request, site_url: str = Form(""), details: str = Form(""), budget: str = Form(""),
                 platform: str = Form("")):
    user = require_user(request)
    if not details.strip() or not site_url.strip():
        flash(request, "Tell us your site and what you'd like done.")
        return _back("#request")
    if not security.allow("fix_request", str(user["id"])):
        return message(request, "Request already sent", "We'll be in touch soon.", link="/fixes", status_code=429)
    rid = store.add_request(user["id"], user["email"], site_url.strip()[:300], platform.strip()[:40], details.strip()[:4000], budget.strip()[:60])
    to = config.FIX_REQUESTS_EMAIL or next(iter(sorted(config.ADMIN_EMAILS)), "")
    if to:
        body = (f"<p><b>Done-for-you request #{rid}</b> from {html.escape(user['email'])} "
                f"({html.escape(plans.for_user(user).name)} plan)</p><p>Site: {html.escape(site_url)}<br>Platform: {html.escape(platform)}"
                f"<br>Budget: {html.escape(budget)}</p><p>{html.escape(details).replace(chr(10), '<br>')}</p>")
        emailer.send(to, f"Fix request #{rid}: {site_url[:60]}", body)
    log.info("fixes.request id=%s user=%s", rid, user["id"])
    flash(request, "Thanks. We'll reply by email within one working day with what we'd do and a fixed price. Nothing is charged until you agree.")
    return _back("#request")


# ---------------- Shopify webhooks ----------------

@router.post("/shopify/webhooks/{topic:path}")
async def webhooks(request: Request, topic: str):
    body = await request.body()
    if not shopify.valid_webhook_hmac(body, request.headers.get("x-shopify-hmac-sha256")):
        return Response(status_code=401)
    shop = shopify.clean_shop(request.headers.get("x-shopify-shop-domain", ""))
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        payload = {}
    shop = shop or shopify.clean_shop(payload.get("shop_domain") or payload.get("myshopify_domain") or "")
    topic = request.headers.get("x-shopify-topic") or topic.replace("-", "/")
    if shop and topic in ("app/uninstalled", "app_uninstalled"):
        store.forget_shop(shop, keep_history=True)
    elif shop and topic in ("shop/redact", "shop_redact"):
        store.forget_shop(shop, keep_history=False)
    # customers/data_request and customers/redact: we hold no data about a store's customers, so there's nothing to send or delete.
    log.info("shopify.webhook topic=%s shop=%s", topic, shop)
    return JSONResponse({"ok": True})
