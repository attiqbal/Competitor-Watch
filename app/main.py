"""The web app. Run locally with:  uvicorn app.main:app --reload"""

from __future__ import annotations

import logging
import secrets
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from starlette.middleware.sessions import SessionMiddleware

from app import analysis, config, crawler, db, emailer, jobs, seo

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")

HERE = Path(__file__).parent
templates = Jinja2Templates(directory=str(HERE / "templates"))
templates.env.globals.update(app_name=config.APP_NAME)
signer = URLSafeTimedSerializer(config.SECRET_KEY, salt="login")
MAX_REPORTS_PER_HOUR = int(config.env("MAX_REPORTS_PER_HOUR", "30"))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init()
    sched = jobs.start_scheduler() if config.ENABLE_SCHEDULER else None
    yield
    if sched:
        sched.shutdown(wait=False)


app = FastAPI(lifespan=lifespan, title=config.APP_NAME)
app.add_middleware(
    SessionMiddleware,
    secret_key=config.SECRET_KEY,
    same_site="lax",
    https_only=config.APP_URL.startswith("https"),
    max_age=60 * 60 * 24 * 30,
)
from app.seo.api import router as seo_router  # noqa: E402

app.include_router(seo_router)
app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")


def current_user(request: Request):
    uid = request.session.get("user_id")
    return db.get_user(uid) if uid else None


def require_user(request: Request):
    user = current_user(request)
    if user is None:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user


def render(request: Request, name: str, **ctx):
    ctx.setdefault("user", current_user(request))
    return templates.TemplateResponse(request, name, ctx)


def message(request: Request, title: str, body: str, link: str | None = None, link_text: str = "Continue"):
    return render(request, "message.html", title=title, body=body, link=link, link_text=link_text)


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
    if db.recent_report_count(60) >= MAX_REPORTS_PER_HOUR:
        return message(request, "Busy right now", "Lots of people are running reports. Please try again in a few minutes.", "/", "Back")
    token = secrets.token_urlsafe(12)
    user = current_user(request)
    db.create_report(token, url, user["id"] if user else None)
    analysis.start(token, url, manual)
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
    for c in data.get("competitors") or []:
        if len(existing) >= config.MAX_COMPETITORS_PER_USER:
            break
        if c["domain"] in existing:
            continue
        new_ids.append(db.add_competitor(user_id, c.get("url") or f"https://{c['domain']}", c["domain"]))
        existing.add(c["domain"])
    _in_background(lambda: [jobs.check_competitor(i) for i in new_ids])


def _in_background(fn) -> None:
    threading.Thread(target=fn, daemon=True).start()


# ---------- login by email link ----------

@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    return render(request, "login.html")


@app.post("/login")
def login(request: Request, email: str = Form(...)):
    return _send_login_link(request, email)


def _send_login_link(request: Request, email: str, next_report: str | None = None):
    email = email.strip().lower()
    if "@" not in email or "." not in email.split("@")[-1]:
        return message(request, "Check your email address", "That email address doesn't look right.", "/login", "Try again")
    token = signer.dumps({"email": email, "report": next_report})
    link = f"{config.APP_URL}/auth?t={token}"
    html = templates.get_template("login_email.html").render(link=link, app_name=config.APP_NAME)
    sent = emailer.send(email, f"Your {config.APP_NAME} sign-in link", html)
    if not sent and not config.RESEND_API_KEY:
        # Development mode only: no email service configured, so show the link on screen.
        return message(request, "Sign-in link (test mode)", "Email isn't set up yet, so here is your sign-in link.", link, "Sign in")
    return message(request, "Check your inbox", f"We've emailed a sign-in link to {email}. It works for one hour.")


@app.get("/auth")
def auth(request: Request, t: str):
    try:
        payload = signer.loads(t, max_age=3600)
    except SignatureExpired:
        return message(request, "Link expired", "That sign-in link has expired. Please ask for a new one.", "/login", "Sign in")
    except BadSignature:
        return message(request, "Link not valid", "That sign-in link isn't valid.", "/login", "Sign in")
    user = db.get_or_create_user(payload["email"])
    request.session["user_id"] = user["id"]
    if payload.get("report"):
        _adopt_report(user["id"], payload["report"])
    return RedirectResponse("/dashboard", status_code=303)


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
        max_competitors=config.MAX_COMPETITORS_PER_USER,
        email_on=bool(config.RESEND_API_KEY),
    )


@app.post("/competitors")
def add_competitor(request: Request, url: str = Form(...)):
    user = require_user(request)
    if len(db.list_competitors(user["id"])) >= config.MAX_COMPETITORS_PER_USER:
        return message(request, "Competitor limit reached", f"You can watch up to {config.MAX_COMPETITORS_PER_USER} competitors.", "/dashboard", "Back")
    try:
        url = crawler.normalise_url(url)
    except ValueError as exc:
        return message(request, "Check the address", str(exc), "/dashboard", "Back")
    cid = db.add_competitor(user["id"], url, crawler.domain_of(url))
    _in_background(lambda: jobs.check_competitor(cid))
    return RedirectResponse("/dashboard", status_code=303)


@app.post("/competitors/{cid}/delete")
def delete_competitor(request: Request, cid: int):
    user = require_user(request)
    db.delete_competitor(user["id"], cid)
    return RedirectResponse("/dashboard", status_code=303)


@app.post("/check-now")
def check_now(request: Request):
    user = require_user(request)
    ids = [c["id"] for c in db.list_competitors(user["id"])]
    _in_background(lambda: [jobs.check_competitor(i, with_keywords=True) for i in ids])
    return message(request, "Checking now", "We're reading your competitors' sites. Changes will appear on your dashboard in a few minutes.", "/dashboard", "Back to dashboard")


@app.post("/digest-now")
def digest_now(request: Request):
    user = require_user(request)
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


@app.get("/health")
def health():
    return {"ok": True}
