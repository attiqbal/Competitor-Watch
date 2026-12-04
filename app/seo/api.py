"""HTTP endpoints for the audit engine (used by the Chrome extension and the web app).

POST /api/seo/audit       {"url": "...", "html": "..." (optional)}  -> one-page audit
POST /api/seo/audit-site  {"url": "..."}                             -> full site audit (slow: 30-90 s)
GET  /api/seo/rules                                                  -> rule catalogue
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app import security
from app.seo import audit as engine
from app.seo import rules

router = APIRouter(prefix="/api/seo", tags=["seo"])
MAX_HTML = 3_000_000


class AuditRequest(BaseModel):
    url: str
    html: str | None = None
    with_vitals: bool = False


def _check_url(url: str) -> str:
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    from urllib.parse import urlparse
    if not security.is_public_host(urlparse(url).hostname or ""):
        raise HTTPException(400, "Please give a public website address.")
    return url


def _limit(bucket: str, key: str) -> None:
    if not security.allow(bucket, key):
        raise HTTPException(429, "Too many audits. Please try again later.")


@router.post("/audit")
def audit_one(req: AuditRequest, request: Request):
    ip = security.client_ip(request)
    if req.html is not None:
        _limit("seo_html_ip", ip)  # no fetch on our side, so a generous limit
        url = req.url.strip() if req.url.strip().startswith(("http://", "https://")) else "https://" + req.url.strip()
    else:
        _limit("seo_audit_ip", ip)
        url = _check_url(req.url)
    if req.html is not None:
        if len(req.html) > MAX_HTML:
            raise HTTPException(413, "Page too large.")
        return engine.audit_html(url, req.html)
    out = engine.audit_page(url, with_vitals=req.with_vitals)
    out.pop("_facts", None)
    return out


@router.post("/audit-site")
def audit_whole_site(req: AuditRequest, request: Request):
    # Slow and fetches many pages, so it needs a signed-in account and has a per-account limit.
    from app.web import current_user

    user = current_user(request)
    if user is None:
        raise HTTPException(401, "Please sign in to audit a whole site.")
    _limit("seo_site_user", str(user["id"]))
    return engine.audit_site(_check_url(req.url), with_vitals=req.with_vitals)


@router.get("/rules")
def rule_catalogue():
    return {"rule_version": rules.RULE_VERSION, "rules": rules.catalogue()}
