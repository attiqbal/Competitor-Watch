"""Google Search Console: clicks, impressions, CTR, position and top queries for the user's own site.

OAuth 2.0 web-server flow with the read-only Search Console scope. Needs GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET
(a Google Cloud OAuth client of type "Web application" with APP_URL/measure/google/callback as a redirect URI,
and the Search Console API switched on). See docs/measurement.md.

What it can't show: Google counts clicks and impressions from AI Overviews and AI Mode inside the normal "Web"
search numbers and gives no separate filter for them, so this is total Google search, not AI-only.

API: https://developers.google.com/webmaster-tools/v1/searchanalytics/query
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote, urlencode

import httpx

from app import config

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/webmasters/v3"
SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
TIMEOUT = 30
TRANSPORT: httpx.BaseTransport | None = None  # tests swap in an httpx.MockTransport
PERIOD_DAYS = 28
LAG_DAYS = 3  # Search Console data is usually complete about 2-3 days later


class GoogleError(RuntimeError):
    pass


def enabled() -> bool:
    return bool(config.env("GOOGLE_CLIENT_ID") and config.env("GOOGLE_CLIENT_SECRET"))


def _client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT, transport=TRANSPORT)


def redirect_uri() -> str:
    return f"{config.APP_URL}/measure/google/callback"


def auth_url(state: str) -> str:
    return AUTH_URL + "?" + urlencode({
        "client_id": config.env("GOOGLE_CLIENT_ID"), "redirect_uri": redirect_uri(), "response_type": "code",
        "scope": SCOPE, "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true", "state": state,
    })


def _token_fields(data: dict) -> dict:
    exp = datetime.now(timezone.utc) + timedelta(seconds=int(data.get("expires_in") or 3600))
    return {"access_token": data["access_token"], "refresh_token": data.get("refresh_token"),
            "expires_at": exp.isoformat(timespec="seconds")}


def _post_token(body: dict) -> dict:
    with _client() as c:
        r = c.post(TOKEN_URL, data={**body, "client_id": config.env("GOOGLE_CLIENT_ID"),
                                    "client_secret": config.env("GOOGLE_CLIENT_SECRET")})
    if r.status_code != 200:
        raise GoogleError(f"Google refused the sign-in ({r.status_code}).")
    return _token_fields(r.json())


def exchange_code(code: str) -> dict:
    return _post_token({"code": code, "grant_type": "authorization_code", "redirect_uri": redirect_uri()})


def refresh(refresh_token: str) -> dict:
    return _post_token({"refresh_token": refresh_token, "grant_type": "refresh_token"})


def _get(token: str, path: str) -> dict:
    with _client() as c:
        r = c.get(API + path, headers={"Authorization": f"Bearer {token}"})
    if r.status_code != 200:
        raise GoogleError(f"Search Console answered {r.status_code}.")
    return r.json()


def _query(token: str, site: str, body: dict) -> list[dict]:
    with _client() as c:
        r = c.post(f"{API}/sites/{quote(site, safe='')}/searchAnalytics/query", json=body,
                   headers={"Authorization": f"Bearer {token}"})
    if r.status_code != 200:
        raise GoogleError(f"Search Console answered {r.status_code} for {site}.")
    return r.json().get("rows") or []


def list_sites(token: str) -> list[str]:
    """Properties this Google account can read (unverified ones left out)."""
    entries = _get(token, "/sites").get("siteEntry") or []
    return [e["siteUrl"] for e in entries if e.get("permissionLevel") != "siteUnverifiedUser"]


def pick_site(sites: list[str], domain: str | None) -> str | None:
    """Prefer the Domain property (sc-domain:example.com), then a URL-prefix property for the same host."""
    if not domain:
        return sites[0] if len(sites) == 1 else None
    d = domain.lower().removeprefix("www.")
    if f"sc-domain:{d}" in sites:
        return f"sc-domain:{d}"
    for s in sites:
        host = s.split("://", 1)[-1].split("/", 1)[0].lower().removeprefix("www.")
        if host == d:
            return s
    return None


def periods(today: date | None = None, days: int = PERIOD_DAYS) -> tuple[tuple[str, str], tuple[str, str]]:
    end = (today or date.today()) - timedelta(days=LAG_DAYS)
    start = end - timedelta(days=days - 1)
    p_end = start - timedelta(days=1)
    p_start = p_end - timedelta(days=days - 1)
    return (start.isoformat(), end.isoformat()), (p_start.isoformat(), p_end.isoformat())


def _totals(rows: list[dict]) -> dict:
    r = rows[0] if rows else {}
    return {"clicks": int(r.get("clicks") or 0), "impressions": int(r.get("impressions") or 0),
            "ctr": round(100 * float(r.get("ctr") or 0), 2), "position": round(float(r.get("position") or 0), 1)}


def collect(token: str, site: str, today: date | None = None, top: int = 15) -> dict:
    (start, end), (p_start, p_end) = periods(today)
    base = {"type": "web", "dataState": "final"}
    cur = _totals(_query(token, site, {**base, "startDate": start, "endDate": end}))
    prev = _totals(_query(token, site, {**base, "startDate": p_start, "endDate": p_end}))
    queries = _query(token, site, {**base, "startDate": start, "endDate": end, "dimensions": ["query"], "rowLimit": top})
    pages = _query(token, site, {**base, "startDate": start, "endDate": end, "dimensions": ["page"], "rowLimit": 10})

    def rows(rs):
        return [{"key": r["keys"][0], "clicks": int(r.get("clicks") or 0), "impressions": int(r.get("impressions") or 0),
                 "ctr": round(100 * float(r.get("ctr") or 0), 1), "position": round(float(r.get("position") or 0), 1)} for r in rs]

    question_words = ("what", "how", "why", "which", "best", "can", "is", "are", "do", "does", "should", "vs")
    q_rows = rows(queries)
    return {
        "site": site, "start": start, "end": end, "prev_start": p_start, "prev_end": p_end,
        "totals": cur, "previous": prev,
        "queries": q_rows,
        "question_queries": [q for q in q_rows if q["key"].split(" ", 1)[0] in question_words or len(q["key"].split()) >= 6],
        "pages": rows(pages),
    }
