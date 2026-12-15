"""Public-launch pages: privacy policy, terms, contact, robots.txt, sitemap.xml and
one-click digest unsubscribe. Also `readiness()`, the launch checklist shown on /admin.

The operator's details (name, address, support email) come from settings, so the
pages never carry made-up company details. Until they are set, the pages say
"details coming soon" and /admin lists them as missing.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from itsdangerous import BadSignature, URLSafeSerializer

from app import config, db
from app.web import PUBLIC_PAGES, message, render

log = logging.getLogger(__name__)
router = APIRouter()

POLICY_UPDATED = "15 December 2026"
_unsub = URLSafeSerializer(config.SECRET_KEY, salt="unsubscribe")



def operator() -> dict:
    return {
        "name": config.COMPANY_NAME,
        "address": config.COMPANY_ADDRESS,
        "number": config.COMPANY_NUMBER,
        "vat": config.VAT_NUMBER,
        "email": config.SUPPORT_EMAIL,
    }


@router.get("/privacy", response_class=HTMLResponse)
def privacy(request: Request):
    return render(request, "legal_privacy.html", op=operator(), updated=POLICY_UPDATED,
                  anon_days=config.ANON_REPORT_DAYS, backup_keep=config.env("BACKUP_KEEP", "7"))


@router.get("/terms", response_class=HTMLResponse)
def terms(request: Request):
    return render(request, "legal_terms.html", op=operator(), updated=POLICY_UPDATED)


@router.get("/contact", response_class=HTMLResponse)
def contact(request: Request):
    return render(request, "contact.html", op=operator())


@router.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    lines = ["User-agent: *"]
    # Private or per-visitor pages: nothing useful for search engines there.
    for path in ("/r/", "/dashboard", "/account", "/admin", "/fixes", "/results/", "/digests/", "/auth",
                 "/login", "/billing/", "/unsubscribe/", "/api/"):
        lines.append(f"Disallow: {path}")
    lines.append("")
    if config.APP_URL.startswith("https"):
        lines.append(f"Sitemap: {config.APP_URL}/sitemap.xml")
    return "\n".join(lines) + "\n"


@router.get("/sitemap.xml")
def sitemap():
    urls = "".join(f"<url><loc>{config.APP_URL}{p}</loc></url>" for p in PUBLIC_PAGES)
    xml = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'
    return Response(xml, media_type="application/xml")


# ---------------- digest unsubscribe ----------------

def unsubscribe_url(user_id: int) -> str:
    return f"{config.APP_URL}/unsubscribe/{_unsub.dumps(int(user_id))}"


def _user_from_token(token: str):
    try:
        uid = _unsub.loads(token)
    except BadSignature:
        return None
    return db.get_user(int(uid))


@router.get("/unsubscribe/{token}", response_class=HTMLResponse)
def unsubscribe_page(request: Request, token: str):
    user = _user_from_token(token)
    if user is None:
        return message(request, "That link doesn't work", "The unsubscribe link is broken or the account no longer exists.",
                       link="/", link_text="Home", status_code=404)
    return render(request, "unsubscribe.html", token=token, email=user["email"], enabled=bool(user["digest_enabled"]))


@router.post("/unsubscribe/{token}")
def unsubscribe(request: Request, token: str):
    """Plain form post from the page above, and RFC 8058 one-click posts from mail apps
    (List-Unsubscribe-Post). Exempt from the cross-site form check, because mail
    providers post from their own servers; the signed token is the proof."""
    user = _user_from_token(token)
    if user is None:
        return Response(status_code=404)
    db.set_digest_enabled(user["id"], False)
    log.info("digest.unsubscribe user=%s", user["id"])
    if "text/html" not in request.headers.get("accept", ""):
        return Response(status_code=200)
    return message(request, "You're unsubscribed",
                   "We won't email your weekly digest any more. It still appears on your dashboard, "
                   "and you can switch emails back on from your account page.",
                   link="/account", link_text="Account settings", icon_name="check")


def unsubscribe_headers(user_id: int) -> dict:
    url = unsubscribe_url(user_id)
    headers = {"List-Unsubscribe": f"<{url}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}
    if config.SUPPORT_EMAIL:
        headers["List-Unsubscribe"] = f"<{url}>, <mailto:{config.SUPPORT_EMAIL}?subject=unsubscribe>"
    return headers


# ---------------- launch readiness (shown on /admin) ----------------

def readiness() -> list[dict]:
    """What a public launch needs, each marked ok / missing. Settings only: this says
    whether something is configured, not that it works. Each item says how to check."""
    from app.intel import dataforseo

    stripe_key = config.env("STRIPE_SECRET_KEY")
    price_keys = ["STRIPE_PRICE_STARTER_MONTHLY", "STRIPE_PRICE_GROWTH_MONTHLY", "STRIPE_PRICE_AGENCY_MONTHLY"]
    dfs_mode = dataforseo.mode()
    items = [
        ("Public https address", config.APP_URL.startswith("https"), "Set APP_URL to your https address.", True),
        ("Sign-in emails (Resend)", bool(config.RESEND_API_KEY), "Set RESEND_API_KEY.", True),
        ("Email sent from your own domain", bool(config.RESEND_API_KEY) and "resend.dev" not in config.EMAIL_FROM,
         "Verify your domain in Resend and set EMAIL_FROM to an address on it.", True),
        ("Business name on legal pages", bool(config.COMPANY_NAME), "Set COMPANY_NAME.", True),
        ("Postal address on legal pages", bool(config.COMPANY_ADDRESS), "Set COMPANY_ADDRESS (UK law requires one).", True),
        ("Support email", bool(config.SUPPORT_EMAIL), "Set SUPPORT_EMAIL.", True),
        ("Admin access", bool(config.ADMIN_EMAILS), "Set ADMIN_EMAILS.", True),
        ("Stripe connected", bool(stripe_key), "Set STRIPE_SECRET_KEY and STRIPE_WEBHOOK_SECRET.", True),
        ("Stripe in live mode", stripe_key.startswith(("sk_live_", "rk_live_")),
         "Test keys take no real money. Switch to live keys, live price ids and a live webhook.", True),
        ("Stripe webhook secret", bool(config.env("STRIPE_WEBHOOK_SECRET")), "Set STRIPE_WEBHOOK_SECRET.", True),
        ("Stripe prices", all(config.env(k) for k in price_keys), "Set the STRIPE_PRICE_* ids.", True),
        ("Search data live (DataForSEO)", dfs_mode == "live",
         f"Mode is '{dfs_mode}'. Set DATAFORSEO_LOGIN/PASSWORD and remove DATAFORSEO_MODE.", True),
        ("AI advice (Anthropic)", bool(config.ANTHROPIC_API_KEY), "Set ANTHROPIC_API_KEY. Without it advice uses simple rules.", False),
        ("Page speed (PageSpeed key)", bool(config.env("PAGESPEED_API_KEY")), "Set PAGESPEED_API_KEY.", False),
        ("Error alerts (Sentry)", bool(config.env("SENTRY_DSN")), "Set SENTRY_DSN.", False),
        ("Shopify one-click fixes", bool(config.SHOPIFY_API_KEY and config.SHOPIFY_API_SECRET),
         "Register the Shopify app (docs/auto-fix.md). Without it, fixes are paste-only.", False),
        ("Google Search Console", bool(config.env("GOOGLE_CLIENT_ID") and config.env("GOOGLE_CLIENT_SECRET")),
         "Create a Google OAuth client (docs/measurement.md).", False),
    ]
    return [{"name": n, "ok": ok, "fix": fix, "required": req} for n, ok, fix, req in items]


def warn_if_not_ready() -> None:
    if not config.IS_PRODUCTION:
        return
    missing = [i["name"] for i in readiness() if i["required"] and not i["ok"]]
    if missing:
        log.warning("Launch checklist not complete (see /admin): %s", "; ".join(missing))


@router.get("/legal")
def legal_redirect():
    return RedirectResponse("/terms", status_code=301)
