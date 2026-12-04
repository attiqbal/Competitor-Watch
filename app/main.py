"""The web app. Run locally with:  uvicorn app.main:app --reload"""

from __future__ import annotations

import hashlib
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from starlette.middleware.sessions import SessionMiddleware

from app import account, admin, billing, config, crawler, db, emailer, jobs, observability, plans, security, seo, tasks
from app.seo import api as seo_api
from app.web import current_user, message, render, require_user, templates

observability.setup()
log = logging.getLogger("app")

HERE = Path(__file__).parent
signer = URLSafeTimedSerializer(config.SECRET_KEY, salt="login")
LOGIN_LINK_MINUTES = 60
# Site-wide safety valve on report volume (each report costs DataForSEO + AI money).
MAX_REPORTS_PER_HOUR = int(config.env("MAX_REPORTS_PER_HOUR", "30"))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    config.check_production_settings()
    db.init()
    if config.ENABLE_WORKERS:
        tasks.start_workers()
    sched = jobs.start_scheduler() if config.ENABLE_SCHEDULER else None
    yield
    if sched:
        sched.shutdown(wait=False)
    tasks.stop_workers()


app = FastAPI(lifespan=lifespan, title=config.APP_NAME, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    SessionMiddleware,
    secret_key=config.SECRET_KEY,
    session_cookie="cw_session",
    same_site="lax",
    https_only=config.APP_URL.startswith("https"),
    max_age=60 * 60 * 24 * 30,
)
security.install(app)
app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
app.include_router(billing.router)
app.include_router(account.router)
app.include_router(admin.router)
app.include_router(seo_api.router)


# ---------- the main flow ----------

@app.get("/", response_class=HTMLResponse)
def home(request: Request, url: str = ""):
    return render(request, "index.html", search_data=seo.enabled(), prefill=url[:200])


@app.post("/analyse")
def analyse(request: Request, url: str = Form(...), competitors: str = Form("")):
    try:
        url = crawler.normalise_url(url)
        manual = [crawler.normalise_url(c) for c in competitors.replace(",", "\n").splitlines() if c.strip()]
    except ValueError as exc:
        return message(request, "Check the address", str(exc), "/", "Try again")
    user = current_user(request)
    ip = security.client_ip(request)
    if not security.allow("analyse_ip", ip):
        return message(request, "Slow down a little", "You've run a lot of reports in the last hour. Please try again later.", "/", "Back", 429)
    if db.recent_report_count(60) >= MAX_REPORTS_PER_HOUR:
        return message(request, "Busy right now", "Lots of people are running reports. Please try again in a few minutes.", "/", "Back", 429)
    plan = plans.for_user(user)
    used = account.reports_this_month(user["id"] if user else None, ip)
    if used >= plan.reports_per_month:
        more = "Upgrade for more reports each month." if user else "Sign in for free to keep your reports, or choose a plan for more."
        return message(request, "Monthly report limit reached",
                       f"The {plan.name} plan includes {plan.reports_per_month} store reports a month. {more}", "/pricing", "See plans", 429)
    token = secrets.token_urlsafe(12)
    db.create_report(token, url, user["id"] if user else None)
    account.set_report_ip(token, ip)
    tasks.enqueue("analysis", {"token": token, "url": url, "manual": manual}, max_attempts=1, priority=tasks.INTERACTIVE)
    return RedirectResponse(f"/r/{token}", status_code=303)


@app.get("/r/{token}", response_class=HTMLResponse)
def report(request: Request, token: str):
    rep = db.get_report(token)
    if rep is None:
        raise HTTPException(404)
    return render(request, "report.html", report=rep, data=rep["data"], token=token)


@app.post("/r/{token}/watch")
def watch(request: Request, token: str, email: str = Form("")):
    rep = db.get_report(token)
    if rep is None or rep["status"] != "done":
        raise HTTPException(404)
    user = current_user(request)
    if user:
        _adopt_report(user["id"], token)
        return RedirectResponse("/dashboard", status_code=303)
    return _send_login_link(request, email, next_report=token)


def _adopt_report(user_id: int, token: str) -> None:
    """Save the report's site as the user's store and its competitors as watched competitors."""
    rep = db.get_report(token)
    if not rep or not rep["data"]:
        return
    db.claim_report(token, user_id)
    data = rep["data"]
    site = (data.get("you") or {}).get("site") or {}
    db.update_store(user_id, data["url"], site.get("title") or data["domain"])
    existing = {crawler.domain_of(c["url"]) for c in db.list_competitors(user_id)}
    new_ids = []
    limit = plans.for_user(db.get_user(user_id)).competitors
    for c in data.get("competitors") or []:
        if len(existing) >= limit:
            break
        if c["domain"] in existing:
            continue
        new_ids.append(db.add_competitor(user_id, c.get("url") or f"https://{c['domain']}", c["domain"]))
        existing.add(c["domain"])
    for cid in new_ids:
        jobs.queue_check(cid)


# ---------- login by email link ----------

def _safe_next(path: str | None) -> str | None:
    """Only allow redirects to our own pages after sign-in."""
    if path and path.startswith("/") and not path.startswith("//") and "\\" not in path:
        return path[:200]
    return None


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = ""):
    if current_user(request) and _safe_next(next):
        return RedirectResponse(_safe_next(next), status_code=303)
    return render(request, "login.html", next=_safe_next(next) or "")


@app.post("/login")
def login(request: Request, email: str = Form(...), next: str = Form("")):
    return _send_login_link(request, email, next_path=_safe_next(next))


def _send_login_link(request: Request, email: str, next_report: str | None = None, next_path: str | None = None):
    email = email.strip().lower()[:254]
    if "@" not in email or "." not in email.split("@")[-1] or any(c.isspace() for c in email):
        return message(request, "Check your email address", "That email address doesn't look right.", "/login", "Try again")
    if not security.allow("login_ip", security.client_ip(request)) or not security.allow("login_email", email):
        return message(request, "Too many sign-in emails", "Please wait a little while before asking for another sign-in link.", "/login", "Back", 429)
    token = signer.dumps({"email": email, "report": next_report, "next": next_path, "n": secrets.token_hex(8)})
    link = f"{config.APP_URL}/auth?t={token}"
    html = templates.get_template("login_email.html").render(link=link, app_name=config.APP_NAME)
    sent = emailer.send(email, f"Your {config.APP_NAME} sign-in link", html)
    if not sent and not config.RESEND_API_KEY and not config.IS_PRODUCTION:
        # Development mode only: no email service configured, so show the link on screen.
        return message(request, "Sign-in link (test mode)", "Email isn't set up yet, so here is your sign-in link.", link, "Sign in")
    return message(request, "Check your inbox", f"We've emailed a sign-in link to {email}. It works once, for one hour.")


def _use_token_once(token: str) -> bool:
    """Record a sign-in link as used. Returns False if it was used before."""
    digest = hashlib.sha256(token.encode()).hexdigest()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(timespec="seconds")
    with db.session() as conn:
        conn.execute("DELETE FROM used_login_tokens WHERE used_at < ?", (cutoff,))
        cur = conn.execute("INSERT OR IGNORE INTO used_login_tokens (token_hash, used_at) VALUES (?, ?)", (digest, db.now()))
        return cur.rowcount == 1


@app.get("/auth")
def auth(request: Request, t: str):
    try:
        payload = signer.loads(t, max_age=LOGIN_LINK_MINUTES * 60)
    except SignatureExpired:
        return message(request, "Link expired", "That sign-in link has expired. Please ask for a new one.", "/login", "Sign in")
    except BadSignature:
        return message(request, "Link not valid", "That sign-in link isn't valid.", "/login", "Sign in")
    if not _use_token_once(t):
        return message(request, "Link already used", "Each sign-in link works once. Please ask for a new one.", "/login", "Sign in")
    user = db.get_or_create_user(payload["email"])
    account.record_login(user["id"])
    request.session.clear()  # fresh session on sign-in
    request.session["user_id"] = user["id"]
    request.session["sv"] = user["session_version"]
    if payload.get("report"):
        _adopt_report(user["id"], payload["report"])
    return RedirectResponse(_safe_next(payload.get("next")) or "/dashboard", status_code=303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", status_code=303)


# ---------- dashboard ----------

@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request):
    user = require_user(request)
    comps = [dict(c) | {"pages": db.count_pages(c["id"])} for c in db.list_competitors(user["id"])]
    return render(
        request,
        "dashboard.html",
        competitors=comps,
        changes=db.recent_changes(user["id"], 40),
        pending=len(db.pending_changes(user["id"])),
        digests=db.list_digests(user["id"]),
        reports=db.list_reports(user["id"]),
        max_competitors=plans.for_user(user).competitors,
        email_on=bool(config.RESEND_API_KEY),
    )


@app.post("/competitors")
def add_competitor(request: Request, url: str = Form(...)):
    user = require_user(request)
    limit = plans.for_user(user).competitors
    if len(db.list_competitors(user["id"])) >= limit:
        return message(request, "Competitor limit reached",
                       f"Your plan watches up to {limit} competitor{'s' if limit != 1 else ''}. Upgrade to watch more.", "/pricing", "See plans")
    try:
        url = crawler.normalise_url(url)
    except ValueError as exc:
        return message(request, "Check the address", str(exc), "/dashboard", "Back")
    cid = db.add_competitor(user["id"], url, crawler.domain_of(url))
    jobs.queue_check(cid, priority=tasks.INTERACTIVE)
    return RedirectResponse("/dashboard", status_code=303)


@app.post("/competitors/{cid}/delete")
def delete_competitor(request: Request, cid: int):
    user = require_user(request)
    db.delete_competitor(user["id"], cid)
    return RedirectResponse("/dashboard", status_code=303)


@app.post("/check-now")
def check_now(request: Request):
    user = require_user(request)
    if not security.allow("action_user", str(user["id"])):
        return message(request, "Slow down a little", "Please wait a minute and try again.", "/dashboard", "Back", 429)
    for c in db.list_competitors(user["id"]):
        jobs.queue_check(c["id"], with_keywords=True, priority=tasks.INTERACTIVE)
    return message(request, "Checking now", "We're reading your competitors' sites. Changes will appear on your dashboard in a few minutes.", "/dashboard", "Back to dashboard")


@app.post("/digest-now")
def digest_now(request: Request):
    user = require_user(request)
    if not security.allow("action_user", str(user["id"])):
        return message(request, "Slow down a little", "Please wait a minute and try again.", "/dashboard", "Back", 429)
    digest_id = jobs.send_digest(user)
    if digest_id is None:
        return message(request, "No competitors yet", "Add a competitor first.", "/dashboard", "Back")
    return RedirectResponse(f"/digests/{digest_id}", status_code=303)


@app.get("/digests/{digest_id}", response_class=HTMLResponse)
def view_digest(request: Request, digest_id: int):
    user = require_user(request)
    d = db.get_digest(user["id"], digest_id)
    if d is None:
        raise HTTPException(404)
    return HTMLResponse(d["html"])


@app.post("/settings")
def settings(request: Request, store_url: str = Form(""), digest_enabled: str = Form("")):
    user = require_user(request)
    if store_url.strip():
        try:
            url = crawler.normalise_url(store_url)
            db.update_store(user["id"], url, user["store_name"] or crawler.domain_of(url))
        except ValueError as exc:
            return message(request, "Check the address", str(exc), "/dashboard", "Back")
    db.set_digest_enabled(user["id"], digest_enabled == "on")
    return RedirectResponse("/dashboard", status_code=303)


# ---------- misc ----------

@app.get("/bot", response_class=HTMLResponse)
def bot(request: Request):
    return message(
        request,
        "About our crawler",
        "CompetitorWatchBot reads public store pages (home page, sitemap and product pages) about once a day, "
        "waits between requests and follows robots.txt. To opt out, disallow CompetitorWatchBot in your robots.txt.",
    )


@app.api_route("/health", methods=["GET", "HEAD"])
def health():
    """Render calls this to know the app is up. It also checks the database answers."""
    try:
        with db.session() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception:  # noqa: BLE001
        log.exception("Health check: database error")
        return JSONResponse({"ok": False}, status_code=503)
    return {"ok": True, "jobs": tasks.stats()}
