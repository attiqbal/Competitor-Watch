"""The account page: plan and usage, billing, sign out everywhere, export and delete.

UK GDPR: people can download everything we hold about them (/account/export) and
delete their account (/account/delete), which removes their competitors, history,
digests and reports, and cancels any Stripe subscription.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app import billing, crawl_access, db, plans
from app.web import message, render, require_user

log = logging.getLogger(__name__)
router = APIRouter()


# ---------- data helpers ----------


def _month_start() -> str:
    now = datetime.now(timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")


def reports_this_month(user_id: int | None, ip: str | None) -> int:
    """Reports run this calendar month by this account, or by this visitor if signed out."""
    with db.session() as conn:
        if user_id is not None:
            return conn.execute(
                "SELECT COUNT(*) FROM reports WHERE user_id = ? AND created_at >= ?", (user_id, _month_start())
            ).fetchone()[0]
        return conn.execute(
            "SELECT COUNT(*) FROM reports WHERE user_id IS NULL AND client_ip = ? AND created_at >= ?",
            (ip, _month_start()),
        ).fetchone()[0]


def set_report_ip(token: str, ip: str) -> None:
    with db.session() as conn:
        conn.execute("UPDATE reports SET client_ip = ? WHERE token = ?", (ip, token))


def record_login(user_id: int) -> None:
    with db.session() as conn:
        conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (db.now(), user_id))


def export_data(user_id: int) -> dict:
    with db.session() as conn:
        user = dict(conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())
        comps = [dict(r) for r in conn.execute("SELECT * FROM competitors WHERE user_id = ?", (user_id,))]
        ids = [c["id"] for c in comps] or [-1]
        marks = ",".join("?" * len(ids))
        changes = [dict(r) for r in conn.execute(f"SELECT * FROM changes WHERE competitor_id IN ({marks})", ids)]
        digests = [dict(r) for r in conn.execute("SELECT id, created_at, subject, change_count, emailed FROM digests WHERE user_id = ?", (user_id,))]
        reports = [dict(r) for r in conn.execute("SELECT token, url, status, created_at FROM reports WHERE user_id = ?", (user_id,))]
        # the signatures themselves are access keys to the shop, so the export lists only where and until when
        sigs = [dict(r) for r in conn.execute("SELECT host, expires_at, created_at FROM crawl_signatures WHERE user_id = ?", (user_id,))]
        shops = [dict(r) for r in conn.execute(
            "SELECT shop, shop_name, primary_url, scopes, store_facts, installed_at, last_scan_at FROM shop_connections WHERE user_id = ?", (user_id,))]
        fixes = [dict(r) for r in conn.execute(
            "SELECT shop, kind, target_label, before, after, status, created_at, applied_at, reverted_at FROM fixes WHERE user_id = ?", (user_id,))]
        fix_requests = [dict(r) for r in conn.execute("SELECT * FROM fix_requests WHERE user_id = ?", (user_id,))]
    return {"exported_at": db.now(), "account": user, "competitors": comps, "changes": changes,
            "digests": digests, "reports": reports, "crawler_signatures": sigs,
            "shopify_connections": shops, "fixes": fixes, "fix_requests": fix_requests}


def delete_user(user_id: int) -> None:
    user = db.get_user(user_id)
    if user is None:
        return
    if user["stripe_subscription_id"] and user["subscription_status"] in plans.LIVE_STATUSES and billing.enabled():
        try:
            billing.stripe("DELETE", f"/subscriptions/{user['stripe_subscription_id']}")
        except Exception:  # noqa: BLE001 - still delete the account; log for a manual refund check
            log.exception("Couldn't cancel subscription for deleted user %s", user_id)
    with db.session() as conn:
        conn.execute("DELETE FROM reports WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM fix_requests WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))  # cascades to competitors, changes, digests
    log.info("account.deleted user=%s", user_id)


def sign_out_everywhere(user_id: int) -> None:
    with db.session() as conn:
        conn.execute("UPDATE users SET session_version = session_version + 1 WHERE id = ?", (user_id,))


# ---------- pages ----------


@router.get("/account", response_class=HTMLResponse)
def account_page(request: Request):
    user = require_user(request)
    plan = plans.for_user(user)
    return render(
        request,
        "account.html",
        plan=plan,
        competitors_used=len(db.list_competitors(user["id"])),
        reports_used=reports_this_month(user["id"], None),
        billing_on=billing.enabled(),
        crawler_signatures=crawl_access.listing(user["id"]),
    )


@router.post("/account/sign-out-everywhere")
def sign_out_all(request: Request):
    user = require_user(request)
    sign_out_everywhere(user["id"])
    request.session.clear()
    return message(request, "Signed out everywhere", "You've been signed out on every device.", "/login", "Sign in again")


@router.get("/account/export")
def export(request: Request):
    user = require_user(request)
    return JSONResponse(
        json.loads(json.dumps(export_data(user["id"]), default=str)),
        headers={"Content-Disposition": 'attachment; filename="competitor-watch-data.json"'},
    )


@router.post("/account/delete")
def delete(request: Request, confirm: str = Form("")):
    user = require_user(request)
    if confirm.strip().lower() != user["email"]:
        return message(request, "Not deleted", "Type your email address exactly to confirm.", "/account", "Back")
    delete_user(user["id"])
    request.session.clear()
    return RedirectResponse("/?deleted=1", status_code=303)
