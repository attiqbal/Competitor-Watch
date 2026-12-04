"""Shopify "crawler access" signatures a store owner gives us for their own store.

Shopify rate-limits unsigned bots hard on store pages. A store owner can create a signature in Shopify
admin (Online Store > Preferences > Crawler access > Create signature) for one domain; it's valid for
up to 3 months. With it, our requests to that domain are recognised as allowed by the owner.

We send a signature only to the exact domain it was made for, and only on reports run for the account
that saved it, never when someone else's report reads that store as a competitor (app/fetch.py run_scope).
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from app import db, fetch
from app.web import message, require_user

router = APIRouter()

_SIG_INPUT = re.compile(r"^[A-Za-z0-9_-]+=\(.*\).*$", re.S)
_SIG = re.compile(r"^[A-Za-z0-9_-]+=:[A-Za-z0-9+/=]+:$")


def _clean(value: str, header: str) -> str:
    v = " ".join((value or "").split())
    if v.lower().startswith(header.lower() + ":"):
        v = v.split(":", 1)[1].strip()
    return v


def _host(value: str) -> str:
    v = (value or "").strip().lower()
    if "://" not in v:
        v = "https://" + v
    return urlparse(v).netloc


def save(user_id: int, domain: str, signature_input: str, signature: str) -> str:
    """Store a signature. Returns the host it applies to. Raises ValueError with a plain message."""
    host = _host(domain)
    if not host or "." not in host:
        raise ValueError("Enter the shop domain the signature was made for, for example yourstore.co.uk.")
    si = _clean(signature_input, "Signature-Input")
    sg = _clean(signature, "Signature")
    if not _SIG_INPUT.match(si):
        raise ValueError("That doesn't look like a Signature-Input value. Copy it from Shopify's Crawler access section.")
    if not _SIG.match(sg):
        raise ValueError("That doesn't look like a Signature value. Copy it from Shopify's Crawler access section.")
    expires = fetch.signature_expiry(si)
    if expires and expires < time.time():
        raise ValueError("That signature has already expired. Create a new one in Shopify.")
    with db.session() as conn:
        conn.execute(
            "INSERT INTO crawl_signatures (user_id, host, signature_input, signature, expires_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (user_id, host) DO UPDATE SET signature_input = excluded.signature_input, "
            "signature = excluded.signature, expires_at = excluded.expires_at, created_at = excluded.created_at",
            (user_id, host, si, sg, expires, db.now()),
        )
    return host


def delete(user_id: int, host: str) -> None:
    with db.session() as conn:
        conn.execute("DELETE FROM crawl_signatures WHERE user_id = ? AND host = ?", (user_id, host))


def for_user(user_id: int | None) -> dict[str, tuple[str, str]]:
    """{host: (signature_input, signature)} for signatures that haven't expired."""
    if user_id is None:
        return {}
    now = int(time.time())
    with db.session() as conn:
        rows = conn.execute(
            "SELECT host, signature_input, signature FROM crawl_signatures WHERE user_id = ? "
            "AND (expires_at IS NULL OR expires_at > ?)", (user_id, now)).fetchall()
    return {r["host"]: (r["signature_input"], r["signature"]) for r in rows}


def listing(user_id: int) -> list[dict]:
    """For the account page: host and expiry only, never the signature itself."""
    with db.session() as conn:
        rows = conn.execute("SELECT host, expires_at FROM crawl_signatures WHERE user_id = ? ORDER BY host", (user_id,)).fetchall()
    out = []
    for r in rows:
        exp = r["expires_at"]
        out.append({
            "host": r["host"],
            "expires": datetime.fromtimestamp(exp, timezone.utc).strftime("%-d %b %Y") if exp else None,
            "expired": bool(exp and exp < time.time()),
        })
    return out


@router.post("/account/crawler-access")
def add(request: Request, domain: str = Form(""), signature_input: str = Form(""), signature: str = Form("")):
    user = require_user(request)
    try:
        host = save(user["id"], domain, signature_input, signature)
    except ValueError as exc:
        return message(request, "Signature not saved", str(exc), "/account#crawler", "Back")
    request.session["flash"] = f"Saved. Reports you run will use this signature for {host}."
    return RedirectResponse("/account#crawler", status_code=303)


@router.post("/account/crawler-access/delete")
def remove(request: Request, host: str = Form("")):
    user = require_user(request)
    delete(user["id"], host)
    return RedirectResponse("/account#crawler", status_code=303)
