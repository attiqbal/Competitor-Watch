"""The "AI search results" page: AI-referred visits and sales, citation trend, Search Console and Bing."""

from __future__ import annotations

import logging
import secrets as pysecrets

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import RedirectResponse

from app import security, tasks
from app.measure import bing, google, service, store
from app.web import flash, message, render, require_user

log = logging.getLogger(__name__)
router = APIRouter()

PAGE = "/results/ai"
MAX_UPLOAD = 2_000_000


def _back(anchor: str = "") -> RedirectResponse:
    return RedirectResponse(PAGE + anchor, status_code=303)


@router.get(PAGE)
def page(request: Request):
    user = require_user(request)
    return render(request, "measure.html", m=service.view(user))


@router.post(PAGE + "/refresh")
def refresh(request: Request):
    user = require_user(request)
    if not security.allow("measure_refresh", str(user["id"])):
        return message(request, "Slow down a little", "These numbers were refreshed several times this hour. Please try later.", PAGE, "Back", 429)
    tasks.enqueue("measure_refresh", {"user_id": user["id"]}, dedupe_key=f"measure:{user['id']}", priority=tasks.INTERACTIVE)
    flash(request, "Reading your latest numbers now. Refresh this page in a minute.")
    return _back()


# ---------------- Google Search Console ----------------

@router.get("/measure/google/connect")
def google_connect(request: Request):
    user = require_user(request)
    if not google.enabled():
        return message(request, "Search Console connect isn't switched on yet",
                       "The Google sign-in keys aren't set on this server (GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET).", PAGE, "Back", 503)
    if not security.allow("measure_connect", str(user["id"])):
        return message(request, "Too many tries", "Please wait a few minutes and try again.", PAGE, "Back", 429)
    state = pysecrets.token_urlsafe(24)
    request.session["google_state"] = state
    return RedirectResponse(google.auth_url(state), status_code=303)


@router.get("/measure/google/callback")
def google_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    user = require_user(request)
    expected = request.session.pop("google_state", None)
    if error:
        flash(request, "Search Console wasn't connected (Google sign-in was cancelled).")
        return _back("#search")
    if not google.enabled() or not code or not expected or not pysecrets.compare_digest(state, expected):
        return message(request, "We couldn't connect Search Console", "The answer from Google didn't check out (it may have expired). Please try again.",
                       PAGE, "Back", 400, "alert")
    try:
        tokens = google.exchange_code(code)
        sites = google.list_sites(tokens["access_token"])
    except google.GoogleError as exc:
        return message(request, "Google didn't let us connect", str(exc), PAGE, "Back", 502, "alert")
    if not tokens.get("refresh_token"):
        return message(request, "Google didn't give us lasting access",
                       "Please remove this app under your Google Account > Security > Third-party access, then connect again.", PAGE, "Back", 400, "alert")
    site = google.pick_site(sites, service.your_domain(user))
    store.save_connection(user["id"], "google", site=site, secret=tokens["refresh_token"], access_token=tokens["access_token"],
                          access_expires_at=tokens["expires_at"], sites=sites)
    if site:
        tasks.enqueue("measure_refresh", {"user_id": user["id"]}, dedupe_key=f"measure:{user['id']}", priority=tasks.INTERACTIVE)
        flash(request, f"Connected Search Console ({site}). Reading your numbers now.")
    elif sites:
        flash(request, "Connected. Pick which Search Console property is your site.")
    else:
        flash(request, "Connected, but this Google account can't see any verified Search Console property.")
    return _back("#search")


@router.post("/measure/google/site")
def google_site(request: Request, site: str = Form("")):
    user = require_user(request)
    conn = store.connection(user["id"], "google")
    if conn and site in conn["sites"]:
        store.set_site(user["id"], "google", site)
        tasks.enqueue("measure_refresh", {"user_id": user["id"]}, dedupe_key=f"measure:{user['id']}", priority=tasks.INTERACTIVE)
        flash(request, f"Using {site}. Reading your numbers now.")
    return _back("#search")


@router.post("/measure/google/disconnect")
def google_disconnect(request: Request):
    user = require_user(request)
    store.forget(user["id"], "google")
    flash(request, "Search Console disconnected. To remove access completely, also remove the app in your Google Account.")
    return _back("#search")


# ---------------- Bing Webmaster Tools ----------------

@router.post("/measure/bing/connect")
def bing_connect(request: Request, site: str = Form(""), api_key: str = Form("")):
    user = require_user(request)
    site, api_key = site.strip()[:200], api_key.strip()[:200]
    if not site or not api_key:
        flash(request, "Add both your site address (as it appears in Bing Webmaster Tools) and your API key.")
        return _back("#bing")
    if not site.startswith(("http://", "https://")):
        site = "https://" + site.rstrip("/") + "/"
    if not security.allow("measure_connect", str(user["id"])):
        return message(request, "Too many tries", "Please wait a few minutes and try again.", PAGE, "Back", 429)
    try:
        bing.query_stats(site, api_key)
    except (bing.BingError, ValueError) as exc:
        flash(request, f"Bing didn't accept that: {exc}")
        return _back("#bing")
    store.save_connection(user["id"], "bing", site=site, secret=api_key)
    tasks.enqueue("measure_refresh", {"user_id": user["id"]}, dedupe_key=f"measure:{user['id']}", priority=tasks.INTERACTIVE)
    flash(request, "Connected Bing Webmaster Tools. Reading your numbers now.")
    return _back("#bing")


@router.post("/measure/bing/disconnect")
def bing_disconnect(request: Request):
    user = require_user(request)
    store.forget(user["id"], "bing")
    flash(request, "Bing Webmaster Tools disconnected. You can also delete the API key in Bing.")
    return _back("#bing")


@router.post("/measure/bing/upload")
async def bing_upload(request: Request, file: UploadFile = File(...)):
    user = require_user(request)
    raw = await file.read(MAX_UPLOAD + 1)
    if len(raw) > MAX_UPLOAD:
        flash(request, "That file is too big. Download one table at a time from Bing's AI Performance report.")
        return _back("#bing")
    try:
        data = bing.parse_ai_csv(raw)
    except bing.BingError as exc:
        flash(request, str(exc))
        return _back("#bing")
    data["filename"] = (file.filename or "")[:120]
    data["rows"] = data["rows"][:200]
    store.add_snapshot(user["id"], "bing_ai", data)
    flash(request, f"Read {len(data['rows'])} rows: {data['total']} citations in Microsoft AI answers.")
    return _back("#bing")
