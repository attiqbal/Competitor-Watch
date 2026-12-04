"""Stripe subscriptions: pricing page, Checkout, the customer portal and webhooks.

How it fits together:
1. /pricing lists the plans. Choosing one POSTs to /billing/checkout, which sends the
   user to a Stripe-hosted Checkout page (card details never touch our server).
2. Growth starts with a 14-day trial, card required, once per account.
3. Stripe tells us what happened through /billing/webhook. The webhook is the only
   thing that changes a user's plan, so a closed tab or a failed redirect can't leave
   the plan wrong.
4. "Manage billing" opens Stripe's customer portal: change plan, update card,
   download invoices, cancel.

Without STRIPE_SECRET_KEY the pricing page still shows, and the buttons explain that
payments aren't switched on yet. Tests call `handle_event()` directly.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app import config, db, plans
from app.web import current_user, message, render

log = logging.getLogger(__name__)
router = APIRouter()

STRIPE_SECRET_KEY = config.env("STRIPE_SECRET_KEY")
STRIPE_WEBHOOK_SECRET = config.env("STRIPE_WEBHOOK_SECRET")
STRIPE_API = config.env("STRIPE_API_BASE", "https://api.stripe.com/v1")
WEBHOOK_TOLERANCE_SECONDS = 300


def enabled() -> bool:
    return bool(STRIPE_SECRET_KEY)


# ---------- Stripe API (plain HTTP, no SDK needed) ----------


def _flatten(data: dict[str, Any], prefix: str = "") -> list[tuple[str, str]]:
    """Stripe wants form encoding with brackets: line_items[0][price]=..."""
    out: list[tuple[str, str]] = []
    for key, value in data.items():
        name = f"{prefix}[{key}]" if prefix else key
        if isinstance(value, dict):
            out += _flatten(value, name)
        elif isinstance(value, list):
            for i, item in enumerate(value):
                if isinstance(item, dict):
                    out += _flatten(item, f"{name}[{i}]")
                else:
                    out.append((f"{name}[{i}]", str(item)))
        elif isinstance(value, bool):
            out.append((name, "true" if value else "false"))
        elif value is not None:
            out.append((name, str(value)))
    return out


def stripe(method: str, path: str, data: dict[str, Any] | None = None, idempotency_key: str | None = None) -> dict:
    headers = {"Authorization": f"Bearer {STRIPE_SECRET_KEY}"}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    resp = httpx.request(
        method,
        f"{STRIPE_API}{path}",
        headers=headers,
        data=_flatten(data) if data and method != "GET" else None,
        params=_flatten(data) if data and method == "GET" else None,
        timeout=30,
    )
    body = resp.json()
    if resp.status_code >= 400:
        msg = (body.get("error") or {}).get("message", resp.text[:300])
        log.error("Stripe %s %s failed (%s): %s", method, path, resp.status_code, msg)
        raise RuntimeError(f"Stripe error: {msg}")
    return body


def verify_signature(payload: bytes, header: str, secret: str, now: float | None = None) -> bool:
    """Check Stripe's Stripe-Signature header (t=timestamp, v1=HMAC-SHA256)."""
    try:
        parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
        signatures = [p.split("=", 1)[1] for p in header.split(",") if p.startswith("v1=")]
        timestamp = int(parts["t"])
    except (KeyError, ValueError):
        return False
    if abs((now or time.time()) - timestamp) > WEBHOOK_TOLERANCE_SECONDS:
        return False
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, s) for s in signatures)


def sign(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    """Make a Stripe-Signature header. Used by tests and for local webhook replay."""
    timestamp = timestamp or int(time.time())
    sig = hmac.new(secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={sig}"


# ---------- users ----------


def _user_by_customer(customer_id: str):
    with db.session() as conn:
        return conn.execute("SELECT * FROM users WHERE stripe_customer_id = ?", (customer_id,)).fetchone()


def _set_customer(user_id: int, customer_id: str) -> None:
    with db.session() as conn:
        conn.execute("UPDATE users SET stripe_customer_id = ? WHERE id = ?", (customer_id, user_id))


def _iso(ts: int | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds") if ts else None


def sync_subscription(sub: dict) -> int | None:
    """Copy a Stripe subscription onto its user. Returns the user id, if we know them."""
    customer = sub.get("customer")
    if isinstance(customer, dict):
        customer = customer.get("id")
    user = _user_by_customer(customer) if customer else None
    if user is None:
        uid = (sub.get("metadata") or {}).get("user_id")
        if uid and str(uid).isdigit():
            user = db.get_user(int(uid))
            if user and customer:
                _set_customer(user["id"], customer)
    if user is None:
        log.warning("Subscription %s for unknown customer %s", sub.get("id"), customer)
        return None

    items = (sub.get("items") or {}).get("data") or []
    price = ((items[0].get("price") or {}).get("id")) if items else None
    plan_key = plans.plan_for_price(price) or (sub.get("metadata") or {}).get("plan")
    status = sub.get("status")
    # Newer Stripe API versions keep the period end on the item, older ones on the subscription.
    period_end = sub.get("current_period_end") or (items[0].get("current_period_end") if items else None)

    if status in plans.LIVE_STATUSES and plan_key in plans.PLANS:
        new_plan = plan_key
    else:
        new_plan = "free"
    with db.session() as conn:
        conn.execute(
            """UPDATE users SET plan = ?, stripe_subscription_id = ?, subscription_status = ?,
                   current_period_end = ?, trial_used = CASE WHEN ? THEN 1 ELSE trial_used END
               WHERE id = ?""",
            (new_plan, sub.get("id"), status, _iso(period_end), 1 if sub.get("trial_start") else 0, user["id"]),
        )
    log.info("billing.sync user=%s plan=%s status=%s", user["id"], new_plan, status)
    return user["id"]


def handle_event(event: dict) -> str:
    """Apply one Stripe event. Safe to call twice with the same event: we only record an
    event once it has been handled, so if handling fails Stripe's retry runs it again."""
    with db.session() as conn:
        if conn.execute("SELECT 1 FROM stripe_events WHERE id = ?", (event["id"],)).fetchone():
            return "duplicate"
    result = _apply(event)
    with db.session() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO stripe_events (id, type, received_at) VALUES (?, ?, ?)",
            (event["id"], event["type"], db.now()),
        )
    return result


def _apply(event: dict) -> str:
    kind = event["type"]
    obj = event["data"]["object"]
    if kind == "checkout.session.completed" and obj.get("mode") == "subscription":
        uid = obj.get("client_reference_id")
        if uid and str(uid).isdigit() and obj.get("customer"):
            _set_customer(int(uid), obj["customer"])
        if obj.get("subscription") and enabled():
            sync_subscription(stripe("GET", f"/subscriptions/{obj['subscription']}"))
    elif kind in ("customer.subscription.created", "customer.subscription.updated",
                  "customer.subscription.deleted", "customer.subscription.paused",
                  "customer.subscription.resumed"):
        sync_subscription(obj)
    elif kind == "invoice.payment_failed":
        # Stripe retries the card and emails the customer (turn on in Stripe settings);
        # the subscription becomes past_due and the user keeps their plan meanwhile.
        log.warning("billing.payment_failed customer=%s invoice=%s", obj.get("customer"), obj.get("id"))
    else:
        return "ignored"
    return "ok"


# ---------- pages ----------


@router.get("/pricing", response_class=HTMLResponse)
def pricing(request: Request):
    user = current_user(request)
    return render(
        request,
        "pricing.html",
        plans=[plans.PLANS[k] for k in plans.ORDER],
        current=plans.for_user(user).key if user else None,
        trial_days=plans.TRIAL_DAYS,
        trial_plan=plans.TRIAL_PLAN,
        trial_available=not (user and user["trial_used"]),
        billing_on=enabled(),
        has_subscription=bool(user and user["stripe_subscription_id"] and user["subscription_status"] in plans.LIVE_STATUSES),
    )


@router.post("/billing/checkout")
def checkout(request: Request, plan: str = Form(...), interval: str = Form("month")):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login?next=/pricing", status_code=303)
    if plan not in plans.PLANS or plan == "free":
        raise HTTPException(400, "Unknown plan")
    interval = "year" if interval == "year" else "month"
    price = plans.price_id(plan, interval)
    if not enabled() or not price:
        return message(request, "Payments aren't switched on yet",
                       "This server hasn't been connected to Stripe yet. Please try again soon.", "/pricing", "Back")
    if user["stripe_subscription_id"] and user["subscription_status"] in plans.LIVE_STATUSES:
        # Already subscribed: plan changes happen in the portal, so nobody pays twice.
        return portal(request)

    customer = user["stripe_customer_id"]
    if not customer:
        customer = stripe("POST", "/customers", {"email": user["email"], "metadata": {"user_id": user["id"]}},
                          idempotency_key=f"customer-{user['id']}")["id"]
        _set_customer(user["id"], customer)

    sub_data: dict[str, Any] = {"metadata": {"user_id": user["id"], "plan": plan}}
    if plan == plans.TRIAL_PLAN and not user["trial_used"]:
        sub_data["trial_period_days"] = plans.TRIAL_DAYS
    session = stripe("POST", "/checkout/sessions", {
        "mode": "subscription",
        "customer": customer,
        "client_reference_id": user["id"],
        "line_items": [{"price": price, "quantity": 1}],
        "subscription_data": sub_data,
        "payment_method_collection": "always",  # card required, even for the trial
        "allow_promotion_codes": True,
        "success_url": f"{config.APP_URL}/billing/success?session_id={{CHECKOUT_SESSION_ID}}",
        "cancel_url": f"{config.APP_URL}/pricing",
    })
    return RedirectResponse(session["url"], status_code=303)


@router.post("/billing/portal")
def portal(request: Request):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    if not enabled() or not user["stripe_customer_id"]:
        return message(request, "No billing account yet", "Choose a plan first.", "/pricing", "See plans")
    session = stripe("POST", "/billing_portal/sessions",
                     {"customer": user["stripe_customer_id"], "return_url": f"{config.APP_URL}/account"})
    return RedirectResponse(session["url"], status_code=303)


@router.get("/billing/success", response_class=HTMLResponse)
def success(request: Request):
    return message(request, "Thank you!",
                   "Your plan is being switched on. It takes a few seconds; your new limits show on your account page.",
                   "/account", "Go to my account")


@router.post("/billing/webhook")
async def webhook(request: Request):
    payload = await request.body()
    if not STRIPE_WEBHOOK_SECRET:
        raise HTTPException(503, "Webhook secret not set")
    if not verify_signature(payload, request.headers.get("stripe-signature", ""), STRIPE_WEBHOOK_SECRET):
        raise HTTPException(400, "Bad signature")
    event = json.loads(payload)
    result = handle_event(event)
    return {"received": True, "result": result}
