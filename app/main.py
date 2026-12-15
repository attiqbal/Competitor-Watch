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
from fastapi.exception_handlers import http_exception_handler
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from app import account, admin, ai_answers, billing, legal, config, crawl_access, crawler, db, demo, emailer, fetch, jobs, observability, plans, progress, report_view, security, seo, tasks
from app.intel import ai_watch
from app.seo import api as seo_api
from app.fixes import routes as fixes_routes
from app.measure import routes as measure_routes
from app.web import current_user, flash, message, render, require_user, templates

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
    legal.warn_if_not_ready()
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


@app.exception_handler(StarletteHTTPException)
async def not_found_page(request: Request, exc: StarletteHTTPException):
    """A friendly page for 404s in the browser; everything else keeps FastAPI's handling."""
    wants_html = "text/html" in request.headers.get("accept", "") and not request.url.path.startswith("/api/")
    if exc.status_code == 404 and wants_html:
        return message(request, "Page not found", "That page doesn't exist, or the link has expired.",
                       link="/", link_text="Go to the home page", status_code=404)
    return await http_exception_handler(request, exc)
app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
app.include_router(legal.router)
app.include_router(billing.router)
app.include_router(account.router)
app.include_router(crawl_access.router)
app.include_router(admin.router)
app.include_router(seo_api.router)
app.include_router(ai_answers.router)
app.include_router(fixes_routes.router)
app.include_router(measure_routes.router)


# ---------- the main flow ----------

_PREVIEW = None


def _preview():
    global _PREVIEW
    if _PREVIEW is None:
        _PREVIEW = report_view.build(demo.sample_report())
    return _PREVIEW


def landing(request: Request, prefill: str = "", error: str | None = None, status_code: int = 200, competitors: str = ""):
    rivals = "\n".join(c.strip() for c in competitors.replace("\n", ",").split(",") if c.strip())[:500]
    resp = render(request, "index.html", search_data=seo.enabled(), prefill=prefill[:200], prefill_competitors=rivals,
                  error=error, preview=_preview())
    resp.status_code = status_code
    return resp


@app.get("/", response_class=HTMLResponse)
def home(request: Request, url: str = "", competitors: str = ""):
    # The Chrome extension links here with ?url=...&competitors=a.com,b.com
    return landing(request, url, competitors=competitors)


@app.post("/analyse")
def analyse(request: Request, url: str = Form(""), competitors: str = Form("")):
    if not url.strip():
        return landing(request, error="Type your website address to start, for example yourstore.co.uk.", status_code=400)
    try:
        url = crawler.normalise_url(url)
        manual = [crawler.normalise_url(c) for c in competitors.replace(",", "\n").splitlines() if c.strip()]
    except ValueError as exc:
        return landing(request, prefill=url, error=f"{exc} Try something like yourstore.co.uk.", status_code=400, competitors=competitors)
    user = current_user(request)
    ip = security.client_ip(request)
    if not security.allow("analyse_ip", ip):
        return landing(request, prefill=url, error="You've run a lot of reports in the last hour. Please try again later.", status_code=429)
    if db.recent_report_count(60) >= MAX_REPORTS_PER_HOUR:
        return landing(request, prefill=url, error="Lots of people are running reports right now. Please try again in a few minutes.", status_code=429)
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


# The steps shown while a report runs. Each step is matched against the progress
# text that app/analysis.py writes, so new wording there still lands on a step.
REPORT_STEPS = [
    ("Reading your site", ("your site", "learning", "reading your", "queued", "starting")),
    ("Finding your competitors", ("finding", "competitor search", "discover")),
    ("Reading competitor sites", ("competitor sites", "reading", "profil")),
    ("Comparing keywords and rankings", ("keyword", "ranking", "comparing")),
    ("Checking SEO health", ("seo", "audit", "health", "speed")),
    ("Writing your advice", ("advice", "writing")),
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
    if rep["status"] in ("running", "queued"):
        return render(request, "report_running.html", report=rep, token=token, domain=crawler.domain_of(rep["url"]),
                      steps=[s for s, _ in REPORT_STEPS], step=_step_of(rep["progress"]))
    if rep["status"] == "failed":
        return render(request, "report_failed.html", report=rep, token=token, friendly_error=_friendly_error(rep["error"]))
    user = current_user(request)
    owns = bool(user and rep["user_id"] == user["id"])
    return render(request, "report.html", report=rep, data=rep["data"], view=report_view.build(rep["data"] or {}),
                  token=token, share_url=f"{config.APP_URL}/r/{token}", created=(rep["created_at"] or "")[:10],
                  fix_sync=owns, applied=progress.applied_keys(user["id"], token) if owns else set())


@app.post("/r/{token}/fixes/{idx}")
def mark_fix(request: Request, token: str, idx: int, done: str = Form("1")):
    """'I've done this' on a report you own: saved with the date, so we can show what changed after it."""
    user = current_user(request)
    rep = db.get_report(token)
    if user is None or rep is None or rep["user_id"] != user["id"] or rep["status"] != "done":
        raise HTTPException(404)
    fixes = report_view.build(rep["data"] or {})["improvements"]
    if not 0 <= idx < len(fixes):
        raise HTTPException(404)
    progress.mark_fix(user["id"], token, str(idx), fixes[idx], done == "1")
    return {"ok": True, "done": done == "1"}


@app.get("/r/{token}/status")
def report_status(token: str):
    """Polled by the 'building your report' screen."""
    rep = db.get_report(token)
    if rep is None:
        raise HTTPException(404)
    return {"status": rep["status"], "progress": rep["progress"], "step": _step_of(rep["progress"]), "steps": len(REPORT_STEPS)}


@app.get("/sample", response_class=HTMLResponse)
def sample(request: Request):
    """A made-up report so visitors can see what they'll get."""
    data = demo.sample_report()
    fake = {"status": "done", "url": data["url"], "created_at": "", "progress": "Done"}
    return render(request, "report.html", report=fake, data=data, view=report_view.build(data), token="sample",
                  share_url=f"{config.APP_URL}/sample", created=None)


@app.get("/privacy/extension", response_class=HTMLResponse)
def extension_privacy():
    """Public URL for the Chrome Web Store listing's privacy policy."""
    page = HERE.parent / "extension" / "store" / "privacy-policy.html"
    if not page.exists():
        raise HTTPException(404)
    return HTMLResponse(page.read_text(encoding="utf-8"))


@app.get("/extension", response_class=HTMLResponse)
def extension_page(request: Request):
    return message(
        request, "Chrome extension",
        "Our free Chrome extension checks the SEO of any page in one click and links straight to a full competitor report. "
        "It's on its way to the Chrome Web Store. Until then, run a free report on your site.",
        "/#start", "Get my free report", icon_name="puzzle",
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


MAX_COMPETITORS_EDIT = 6


def _can_edit_report(request: Request, rep: dict) -> bool:
    """The person who ran the report: its signed-in owner, or the same visitor (by IP) for a report made signed out."""
    user = current_user(request)
    if rep.get("user_id"):
        return bool(user and user["id"] == rep["user_id"])
    return bool(rep.get("client_ip")) and rep.get("client_ip") == security.client_ip(request)


@app.post("/r/{token}/competitors")
def edit_competitors(request: Request, token: str, keep: list[str] = Form([]), add: list[str] = Form([]),
                     extra: str = Form("")):
    """The owner confirms, removes or adds competitors; the report is rebuilt with exactly that list.

    Search data for sites already looked at is cached, so this mostly costs the new competitors' lookups.
    It updates the same report rather than starting a new one, so it doesn't use up a monthly report."""
    rep = db.get_report(token)
    if rep is None or rep["status"] != "done" or not rep["data"]:
        raise HTTPException(404)
    if not _can_edit_report(request, rep):
        return message(request, "Only the person who ran this report can change its competitors",
                       "Run your own free report to pick your competitors.", "/", "Get my report", 403)
    if not security.allow("analyse_ip", security.client_ip(request)):
        return message(request, "Too many changes", "Please try again in a little while.", f"/r/{token}", "Back to the report", 429)
    data = rep["data"]
    own = data.get("domain") or crawler.domain_of(rep["url"])
    before = [c["domain"] for c in data.get("competitors") or []]
    known_urls = {c["domain"]: c.get("url") for c in data.get("competitors") or [] if c.get("url")}
    chosen: dict[str, str] = {}  # domain -> address to read
    bad: list[str] = []
    for raw in list(keep) + list(add) + [x for x in extra.replace(",", "\n").splitlines()]:
        raw = raw.strip()
        if not raw:
            continue
        try:
            url = crawler.normalise_url(known_urls.get(raw) or raw)
        except ValueError:
            bad.append(raw[:60])
            continue
        d = crawler.domain_of(url)
        if d and d != own and d not in chosen:
            chosen[d] = url
    if bad:
        return message(request, "Some addresses didn't look right",
                       "These don't look like website addresses: " + ", ".join(bad) + ". Go back and check them.",
                       f"/r/{token}#competitors-edit", "Back to the report", 400)
    if not chosen:
        return message(request, "Pick at least one competitor",
                       "Tick a competitor to keep, or type a website address.", f"/r/{token}#competitors-edit", "Back to the report", 400)
    chosen = dict(list(chosen.items())[:MAX_COMPETITORS_EDIT])
    removed = sorted((set(before) | set(data.get("removed_competitors") or [])) - set(chosen))
    db.update_report(token, status="running", progress="Starting", error=None)
    tasks.enqueue("analysis", {"token": token, "url": rep["url"], "manual": list(chosen.values()),
                               "removed": removed, "confirmed": True}, max_attempts=1, priority=tasks.INTERACTIVE)
    return RedirectResponse(f"/r/{token}", status_code=303)


def _adopt_report(user_id: int, token: str) -> None:
    """Save the report's site as the user's store and its competitors as watched competitors."""
    rep = db.get_report(token)
    if not rep or not rep["data"]:
        return
    db.claim_report(token, user_id)
    data = rep["data"]
    site = (data.get("you") or {}).get("site") or {}
    db.update_store(user_id, data["url"], site.get("title") or data["domain"])
    progress.record_report(user_id, token, data)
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
    if current_user(request):
        return RedirectResponse(_safe_next(next) or "/dashboard", status_code=303)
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
        return message(request, "Sign-in link (test mode)", "Email isn't set up yet, so here is your sign-in link.", link, "Sign in", icon_name="mail")
    return message(request, "Check your inbox", f"We've emailed a sign-in link to {email}. It works once, for one hour.", icon_name="mail")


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
    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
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
        max_competitors=plans.for_user(user).competitors,
        email_on=bool(config.RESEND_API_KEY),
        ai_answers=ai_watch.summary(user),
        ai_questions=ai_watch.questions_for(user),
        ai_limit=ai_watch.question_limit(user),
        results=progress.summary(user["id"]),
        rank_cap=plans.for_user(user).rank_keywords,
        can_recheck=progress.can_recheck_now(user["id"]),
        search_on=progress.dataforseo.enabled(),
    )


@app.post("/results/keywords")
def add_tracked_keyword(request: Request, keyword: str = Form("")):
    user = require_user(request)
    err = progress.add_keyword(user["id"], keyword)
    flash(request, err or "Added. We'll check where you rank for it on the next re-check.")
    return RedirectResponse("/dashboard#results", status_code=303)


@app.post("/results/keywords/{kid}/delete")
def remove_tracked_keyword(request: Request, kid: int):
    user = require_user(request)
    progress.remove_keyword(user["id"], kid)
    flash(request, "Stopped tracking that search.")
    return RedirectResponse("/dashboard#results", status_code=303)


@app.post("/results/recheck")
def recheck_ranks(request: Request):
    """Check tracked searches on Google now (at most about once a day; each check costs a fraction of a penny)."""
    user = require_user(request)
    if not progress.can_recheck_now(user["id"]):
        flash(request, "Rankings were checked in the last day. Google positions rarely change faster than that.")
    elif progress.queue_rank_check(user["id"], priority=tasks.INTERACTIVE):
        flash(request, "Checking your searches on Google. Results arrive in about 5 to 10 minutes.")
    else:
        flash(request, "Rank checks need search data switched on (a DataForSEO login).")
    return RedirectResponse("/dashboard#results", status_code=303)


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
        flash(request, f"Check the address: {exc}")
        return RedirectResponse("/dashboard", status_code=303)
    cid = db.add_competitor(user["id"], url, crawler.domain_of(url))
    jobs.queue_check(cid, priority=tasks.INTERACTIVE)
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
    if not security.allow("action_user", str(user["id"])):
        return message(request, "Slow down a little", "Please wait a minute and try again.", "/dashboard", "Back", 429)
    for c in db.list_competitors(user["id"]):
        jobs.queue_check(c["id"], with_keywords=True, priority=tasks.INTERACTIVE)
    flash(request, "Checking your competitors now. New changes will show here in a few minutes.")
    return RedirectResponse("/dashboard", status_code=303)


@app.post("/digest-now")
def digest_now(request: Request):
    user = require_user(request)
    if not security.allow("action_user", str(user["id"])):
        return message(request, "Slow down a little", "Please wait a minute and try again.", "/dashboard", "Back", 429)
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


@app.get("/settings")
def settings_page():
    return RedirectResponse("/account", status_code=303)


@app.post("/settings")
def settings(request: Request, store_url: str = Form(""), digest_enabled: str = Form(""), next: str = Form("/account")):
    user = require_user(request)
    back = _safe_next(next) or "/account"
    if store_url.strip():
        try:
            url = crawler.normalise_url(store_url)
            db.update_store(user["id"], url, user["store_name"] or crawler.domain_of(url))
        except ValueError as exc:
            flash(request, f"Check the address: {exc}")
            return RedirectResponse(back, status_code=303)
    db.set_digest_enabled(user["id"], digest_enabled == "on")
    flash(request, "Settings saved.")
    return RedirectResponse(back, status_code=303)


# ---------- misc ----------

@app.get("/bot", response_class=HTMLResponse)
def bot(request: Request):
    return message(
        request,
        "About our crawler",
        "CompetitorWatchBot reads public store pages (home page, sitemap and product pages) about once a day. "
        "It names itself in every request and never pretends to be a browser, follows robots.txt, reads one page "
        "at a time per site, waits between requests and slows down further when a site answers 429 or 503. "
        "If a store still refuses it, we may ask DataForSEO's crawler (RSiteAuditor) for that page instead, and say so "
        "in the report. To opt out of both, disallow CompetitorWatchBot and RSiteAuditor in your robots.txt.",
        icon_name="bot",
    )


@app.get("/.well-known/http-message-signatures-directory")
def bot_key_directory(request: Request):
    """Public key for our Web Bot Auth signatures (IETF draft-meunier-http-message-signatures-directory),
    so sites (Shopify, Cloudflare) can check that signed requests really come from CompetitorWatchBot."""
    key = fetch.bot_key()
    if key is None:
        return JSONResponse({"error": "Request signing is not set up"}, status_code=404)
    headers = key.sign_headers(request.url.netloc, None, tag="http-message-signatures-directory", ttl=300)
    return JSONResponse({"keys": [key.jwk]}, headers=headers,
                        media_type="application/http-message-signatures-directory+json")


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
