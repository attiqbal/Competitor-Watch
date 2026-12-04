"""HTTP endpoints for the audit engine (used by the Chrome extension and the web app).

POST /api/seo/audit       {"url": "...", "html": "..." (optional)}  -> one-page audit
POST /api/seo/audit-site  {"url": "..."}                             -> full site audit (slow: 30-90 s)
GET  /api/seo/rules                                                  -> rule catalogue
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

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
    host = urlparse(url).hostname or ""
    if not host or host in ("localhost",) or host.startswith(("127.", "10.", "192.168.", "169.254.")) or host.endswith(".internal"):
        raise HTTPException(400, "Please give a public website address.")
    return url


@router.post("/audit")
def audit_one(req: AuditRequest):
    url = _check_url(req.url)
    if req.html is not None:
        if len(req.html) > MAX_HTML:
            raise HTTPException(413, "Page too large.")
        return engine.audit_html(url, req.html)
    out = engine.audit_page(url, with_vitals=req.with_vitals)
    out.pop("_facts", None)
    return out


@router.post("/audit-site")
def audit_whole_site(req: AuditRequest):
    return engine.audit_site(_check_url(req.url), with_vitals=req.with_vitals)


@router.get("/rules")
def rule_catalogue():
    return {"rule_version": rules.RULE_VERSION, "rules": rules.catalogue()}
