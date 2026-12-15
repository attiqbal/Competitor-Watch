"""Shared helpers for web pages: templates, the signed-in user, and simple message pages.

Route modules (main, billing, account, admin...) import from here, so none of them
has to import app.main.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.templating import Jinja2Templates

from datetime import datetime

from app import config, db, plans, report_view

HERE = Path(__file__).parent
# Pages search engines may index (also listed in sitemap.xml). Every other page gets noindex.
PUBLIC_PAGES = ["/", "/sample", "/pricing", "/extension", "/bot", "/privacy", "/terms", "/contact"]
templates = Jinja2Templates(directory=str(HERE / "templates"))
templates.env.globals.update(
    app_name=config.APP_NAME,
    compact=report_view.fmt_compact,
    money=report_view.fmt_money,
    ordinal=lambda n: "th" if 10 <= (n or 0) % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get((n or 0) % 10, "th"),
    asset_v="7",
    app_url=config.APP_URL,
    company_name=config.COMPANY_NAME,
    public_pages=PUBLIC_PAGES,
    year=datetime.now().year,
)


def current_user(request: Request):
    """The signed-in user, or None. Signing out everywhere bumps session_version,
    which makes every older session cookie stop working."""
    uid = request.session.get("user_id")
    if not uid:
        return None
    user = db.get_user(uid)
    if user is None or request.session.get("sv", 1) != user["session_version"]:
        request.session.clear()
        return None
    return user


def require_user(request: Request):
    user = current_user(request)
    if user is None:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user


def require_admin(request: Request):
    user = require_user(request)
    if user["email"] not in config.ADMIN_EMAILS:
        raise HTTPException(404)
    return user


def flash(request: Request, text: str) -> None:
    """A one-line note shown at the top of the next page (e.g. "Settings saved.")."""
    request.session["flash"] = text


def render(request: Request, name: str, **ctx):
    ctx.setdefault("user", current_user(request))
    ctx.setdefault("flash", request.session.pop("flash", None))
    ctx.setdefault("plan", plans.for_user(ctx["user"]))
    ctx.setdefault("is_admin", bool(ctx["user"] and ctx["user"]["email"] in config.ADMIN_EMAILS))
    return templates.TemplateResponse(request, name, ctx)


def message(request: Request, title: str, body: str, link: str | None = None, link_text: str = "Continue",
            status_code: int = 200, icon_name: str = "info"):
    resp = render(request, "message.html", title=title, body=body, link=link, link_text=link_text, icon_name=icon_name)
    resp.status_code = status_code
    return resp
