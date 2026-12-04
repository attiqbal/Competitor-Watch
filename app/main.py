"""The web app. Run locally with:  uvicorn app.main:app --reload"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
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

from app import analysis, config, crawler, db, demo, emailer, jobs, report_view, seo

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")

HERE = Path(__file__).parent
templates = Jinja2Templates(directory=str(HERE / "templates"))
templates.env.globals.update(
    app_name=config.APP_NAME,
    compact=report_view.fmt_compact,
    money=report_view.fmt_money,
    ordinal=lambda n: "th" if 10 <= (n or 0) % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get((n or 0) % 10, "th"),
    asset_v="3",
    year=datetime.now().year,
)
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
app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")


def current_user(request: Request):
    uid = request.session.get("user_id")
    return db.get_user(uid) if uid else None


def require_user(request: Request):
    user = current_user(request)
    if user is None:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user


def flash(request: Request, text: str) -> None:
    request.session["flash"] = text


def render(request: Request, name: str, **ctx):
    ctx.setdefault("user", current_user(request))
    ctx.setdefault("flash", request.session.pop("flash", None))
    return templates.TemplateResponse(request, name, ctx)


def message(request: Request, title: str, body: str, link: str | None = None, link_text: str = "Continue",
            icon_name: str = "info", tone: str = "brand"):
    return render(request, "message.html", title=title, body=body, link=link, link_text=link_text,
                  icon_name=icon_name, tone=tone)


# ---------- the main flow ----------

_PREVIEW = None


def _preview():
    global _PREVIEW
    if _PREVIEW is None:
        _PREVIEW = report_view.build(demo.sample_report())
    return _PREVIEW


def landing(request: Request, prefill: str = "", error: str | None = None, status_code: int = 200):
    resp = render(request, "index.html", search_data=seo.enabled(), prefill=prefill[:200], error=error, preview=_preview())
    resp.status_code = status_code
    return resp


@app.get("/", response_class=HTMLResponse)
def home(request: Request, url: str = ""):
    return landing(request, url)


@app.post("/analyse")
def analyse(request: Request, url: str = Form(""), competitors: str = Form("")):
    if not url.strip():
        return landing(request, error="Type your website address to start, for example yourstore.co.uk.", status_code=400)
    try:
        url = crawler.normalise_url(url)
        manual = [crawler.normalise_url(c) for c in competitors.replace(",", "\n").splitlines() if c.strip()]
    except ValueError as exc:
        return landing(request, prefill=url, error=f"{exc} Try something like yourstore.co.uk.", status_code=400)
    if db.recent_report_count(60) >= MAX_REPORTS_PER_HOUR:
        return landing(request, prefill=url, error="Lots of people are running reports right now. Please try again in a few minutes.", status_code=429)
    token = secrets.token_urlsafe(12)
    user = current_user(request)
    db.create_report(token, url, user["id"] if user else None)
    analysis.start(token, url, manual)
    return RedirectResponse(f"/r/{token}", status_code=303)


REPORT_STEPS = [
    ("Reading your site", ("your site", "learning", "reading your")),
    ("Finding your competitors", ("finding", "competitor search", "discover")),
    ("Reading competitor sites", ("competitor sites", "reading", "profil")),
    ("Comparing keywords and rankings", ("keyword", "ranking", "comparing")),
    ("Checking SEO health", ("seo", "audit", "health", "speed")),
    ("Writing your advice", ("advice", "writing", "ai")),
]


def _step_of(progress: str | None) -> int:
    text = (progress or "").lower()
    found = 0
    for i, (_, words) in enumerate(REPORT_STEPS):
        if any(w in text for w in words):
            found = i
    return found


def _friendly_error(err: str | None) -> str:
    e = (err or "").lower()
    if any(w in e for w in ("name or service", "resolve", "getaddrinfo", "nodename")):
        return "We couldn't find that website. Check the address is spelled right and the site is live."
    if any(w in e for w in ("timed out", "timeout")):
        return "That website took too long to answer. It may be busy or down. Try again in a minute."
    if any(w in e for w in ("403", "forbidden", "blocked", "429", "robots")):
        return "That website blocked our checker. Some shops do this. Try again later, or contact us and we'll take a look."
    return "Something went wrong while building the report. Please try again; if it keeps happening, let us know."


@app.get("/r/{token}", response_class=HTMLResponse)
def report(request: Request, token: str):
    rep = db.get_report(token)
    if rep is None:
        raise HTTPException(404)
    if rep["status"] == "running":
        return render(request, "report_running.html", report=rep, token=token, domain=crawler.domain_of(rep["url"]),
                      steps=[s for s, _ in REPORT_STEPS], step=_step_of(rep["progress"]))
    if rep["status"] == "failed":
        return render(request, "report_failed.html", report=rep, token=token, friendly_error=_friendly_error(rep["error"]))
    return render(request, "report.html", report=rep, data=rep["data"], view=report_view.build(rep["data"] or {}),
                  token=token, share_url=f"{config.APP_URL}/r/{token}", created=(rep["created_at"] or "")[:10])


@app.get("/r/{token}/status")
def report_status(token: str):
    rep = db.get_report(token)
    if rep is None:
        raise HTTPException(404)
    return {"status": rep["status"], "progress": rep["progress"], "step": _step_of(rep["progress"]), "steps": len(REPORT_STEPS)}


@app.get("/sample", response_class=HTMLResponse)
def sample(request: Request):
    data = demo.sample_report()
    fake = {"status": "done", "url": data["url"], "created_at": "", "progress": "Done"}
    return render(request, "report.html", report=fake, data=data, view=report_view.build(data), token="sample",
                  share_url=f"{config.APP_URL}/sample", created=None)


PLANS = [
    {"key": "free", "name": "Free", "for": "Try it on your own shop", "monthly": 0, "yearly": 0,
     "cta": "Get my free report", "features": ["Unlimited one-off reports", "Up to 3 competitors per report", "Top 5 fixes", "Chrome extension"],
     "off": ["Weekly competitor email", "Price and product tracking"]},
    {"key": "starter", "name": "Starter", "for": "One shop, keeping an eye on the competition", "monthly": 19, "yearly": 190,
     "cta": "Start 14-day free trial", "features": ["Watch 3 competitors", "Weekly email digest", "Price and new-product alerts", "Full fix list with progress tracking", "Monthly re-check of your SEO"]},
    {"key": "growth", "name": "Growth", "for": "Growing shops that want to win more searches", "monthly": 49, "yearly": 490, "featured": True,
     "cta": "Start 14-day free trial", "features": ["Watch 10 competitors", "Daily checks, alerts within 24 hours", "Keyword and ranking tracking (200 searches)", "AI assistant visibility", "Weekly SEO re-check of your whole site"]},
    {"key": "pro", "name": "Pro", "for": "Several shops, or agencies looking after clients", "monthly": 129, "yearly": 1290,
     "cta": "Start 14-day free trial", "features": ["5 shops, 25 competitors each", "1,000 tracked searches", "White-label PDF reports", "Team members", "Priority support"]},
]


@app.get("/pricing", response_class=HTMLResponse)
def pricing(request: Request):
    return render(request, "pricing.html", plans=PLANS)


@app.get("/extension", response_class=HTMLResponse)
def extension_page(request: Request):
    return message(
        request,
        "Chrome extension",
        "Our free Chrome extension checks the SEO of any page in one click and links straight to a full competitor report. "
        "It's on its way to the Chrome Web Store. Until then, run a free report on your site.",
        "/#start",
        "Get my free report",
        icon_name="puzzle",
    )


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
def login_form(request: Request, plan: str = ""):
    if current_user(request):
        return RedirectResponse("/dashboard", status_code=303)
    chosen = next((p for p in PLANS if p["key"] == plan and p["monthly"]), None)
    return render(request, "login.html", plan=chosen)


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
        return message(request, "Sign-in link (test mode)", "Email isn't set up yet, so here is your sign-in link.", link, "Sign in", icon_name="mail")
    return message(request, "Check your inbox", f"We've emailed a sign-in link to {email}. It works for one hour.", icon_name="mail")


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

def _latest_view(user_id: int):
    for r in db.list_reports(user_id):
        if r["status"] == "done":
            rep = db.get_report(r["token"])
            if rep and rep["data"]:
                return r["token"], report_view.build(rep["data"])
    return None, None


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request):
    user = require_user(request)
    comps = [dict(c) | {"pages": db.count_pages(c["id"])} for c in db.list_competitors(user["id"])]
    changes = db.recent_changes(user["id"], 60)
    week_ago = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=7)).isoformat()
    report_token, latest = _latest_view(user["id"])
    checked = [c["last_checked"] for c in comps if c["last_checked"]]
    return render(
        request,
        "dashboard.html",
        competitors=comps,
        changes=changes,
        changes_week=sum(1 for c in changes if (c["detected_at"] or "") >= week_ago),
        categories=sorted({c["category"] for c in changes}),
        pending=len(db.pending_changes(user["id"])),
        digests=db.list_digests(user["id"]),
        reports=db.list_reports(user["id"]),
        latest=latest,
        latest_token=report_token,
        last_checked=max(checked) if checked else None,
        max_competitors=config.MAX_COMPETITORS_PER_USER,
        email_on=bool(config.RESEND_API_KEY),
    )


@app.post("/competitors")
def add_competitor(request: Request, url: str = Form(...)):
    user = require_user(request)
    if len(db.list_competitors(user["id"])) >= config.MAX_COMPETITORS_PER_USER:
        flash(request, f"You can watch up to {config.MAX_COMPETITORS_PER_USER} competitors on your plan.")
        return RedirectResponse("/dashboard", status_code=303)
    try:
        url = crawler.normalise_url(url)
    except ValueError as exc:
        flash(request, f"Check the address: {exc}")
        return RedirectResponse("/dashboard", status_code=303)
    cid = db.add_competitor(user["id"], url, crawler.domain_of(url))
    _in_background(lambda: jobs.check_competitor(cid))
    flash(request, f"Added {crawler.domain_of(url)}. We're reading their site now.")
    return RedirectResponse("/dashboard", status_code=303)


@app.post("/competitors/{cid}/delete")
def delete_competitor(request: Request, cid: int):
    user = require_user(request)
    db.delete_competitor(user["id"], cid)
    flash(request, "Stopped watching that competitor.")
    return RedirectResponse("/dashboard", status_code=303)


@app.post("/check-now")
def check_now(request: Request):
    user = require_user(request)
    ids = [c["id"] for c in db.list_competitors(user["id"])]
    _in_background(lambda: [jobs.check_competitor(i, with_keywords=True) for i in ids])
    flash(request, "Checking your competitors now. New changes will show here in a few minutes.")
    return RedirectResponse("/dashboard", status_code=303)


@app.post("/digest-now")
def digest_now(request: Request):
    user = require_user(request)
    digest_id = jobs.send_digest(user)
    if digest_id is None:
        flash(request, "Add a competitor first, then we can build your digest.")
        return RedirectResponse("/dashboard", status_code=303)
    return RedirectResponse(f"/digests/{digest_id}", status_code=303)


@app.get("/digests/{digest_id}", response_class=HTMLResponse)
def view_digest(request: Request, digest_id: int):
    user = require_user(request)
    d = db.get_digest(user["id"], digest_id)
    if d is None:
        raise HTTPException(404)
    return HTMLResponse(d["html"])


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    user = require_user(request)
    return render(request, "settings.html", email_on=bool(config.RESEND_API_KEY),
                  competitors=db.list_competitors(user["id"]), max_competitors=config.MAX_COMPETITORS_PER_USER)


@app.post("/settings")
def settings(request: Request, store_url: str = Form(""), digest_enabled: str = Form(""), next: str = Form("/settings")):
    user = require_user(request)
    if store_url.strip():
        try:
            url = crawler.normalise_url(store_url)
            db.update_store(user["id"], url, user["store_name"] or crawler.domain_of(url))
        except ValueError as exc:
            flash(request, f"Check the address: {exc}")
            return RedirectResponse("/settings", status_code=303)
    db.set_digest_enabled(user["id"], digest_enabled == "on")
    flash(request, "Settings saved.")
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/settings", status_code=303)


# ---------- misc ----------

@app.get("/bot", response_class=HTMLResponse)
def bot(request: Request):
    return message(
        request,
        "About our crawler",
        "CompetitorWatchBot reads public store pages (home page, sitemap and product pages) about once a day, "
        "waits between requests and follows robots.txt. To opt out, disallow CompetitorWatchBot in your robots.txt.",
        icon_name="bot",
    )


@app.get("/health")
def health():
    return {"ok": True}
