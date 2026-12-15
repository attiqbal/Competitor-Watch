"""Web security: request ids and access logs, security headers, cross-site request
protection, and rate limits.

Cross-site request forgery: session cookies are SameSite=Lax, and on top of that every
form POST must come from our own pages (its Origin or Referer must be this site).
Paths in CSRF_EXEMPT_PREFIXES (the Stripe webhook, the JSON API used by the Chrome
extension) authenticate themselves another way.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app import config, observability

log = logging.getLogger("app.access")

CSRF_EXEMPT_PREFIXES = tuple(
    p.strip() for p in config.env("CSRF_EXEMPT_PREFIXES", "/billing/webhook,/api/,/shopify/webhooks,/unsubscribe/").split(",") if p.strip()
)
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

CSP = "; ".join(
    [
        "default-src 'self'",
        "img-src 'self' data: https:",
        "style-src 'self' 'unsafe-inline'",
        "script-src 'self' 'unsafe-inline'",
        "connect-src 'self'",
        "font-src 'self' data:",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        # Checkout and the billing portal are on Stripe: our forms redirect there.
        "form-action 'self' https://checkout.stripe.com https://billing.stripe.com",
    ]
)


def client_ip(request: Request) -> str:
    # Uvicorn runs with --proxy-headers on Render, so this is the visitor's address.
    return request.client.host if request.client else "unknown"


# ---------- rate limits ----------


class RateLimiter:
    """Sliding-window counter kept in memory. Fine for one app process; if the app ever
    runs on several machines, move this to the database or Redis."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window_seconds: int) -> bool:
        """Record one attempt. Returns False if this attempt is over the limit."""
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and q[0] <= now - window_seconds:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            if len(self._hits) > 50_000:  # keep memory bounded
                for k in [k for k, v in self._hits.items() if not v][:10_000]:
                    del self._hits[k]
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()

# Limits are "count per seconds". Tune with env vars without a deploy of new code.
LIMITS = {
    "login_ip": (int(config.env("RATE_LOGIN_PER_IP_HOUR", "20")), 3600),
    "login_email": (int(config.env("RATE_LOGIN_PER_EMAIL_HOUR", "5")), 3600),
    "analyse_ip": (int(config.env("RATE_ANALYSE_PER_IP_HOUR", "10")), 3600),
    "paste_fix_ip": (int(config.env("RATE_PASTE_FIX_PER_IP_HOUR", "30")), 3600),
    "shopify_connect": (10, 3600),
    "fix_request": (5, 3600),
    "measure_refresh": (6, 3600),
    "measure_connect": (10, 3600),
    "action_user": (int(config.env("RATE_ACTIONS_PER_USER_MINUTE", "30")), 60),
    "seo_audit_ip": (int(config.env("RATE_SEO_AUDIT_PER_IP_HOUR", "60")), 3600),
    "seo_html_ip": (int(config.env("RATE_SEO_HTML_PER_IP_HOUR", "600")), 3600),
    "seo_site_user": (int(config.env("RATE_SEO_SITE_PER_USER_HOUR", "10")), 3600),
    "global_ip": (int(config.env("RATE_REQUESTS_PER_IP_MINUTE", "300")), 60),
}


def is_public_host(host: str) -> bool:
    """True if every address the host name resolves to is on the public internet.
    Stops server-side fetches being pointed at our own machine or private networks."""
    import ipaddress
    import socket

    host = (host or "").strip("[]").lower()
    if not host or host == "localhost" or host.endswith((".internal", ".local", ".localhost")):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError):
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            return False
    return bool(infos)


def allow(bucket: str, key: str) -> bool:
    limit, window = LIMITS[bucket]
    return limiter.hit(f"{bucket}:{key}", limit, window)


# ---------- middleware ----------


def _same_origin(request: Request) -> bool:
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source or source == "null":
        # Old browsers and some privacy tools send neither. SameSite=Lax cookies still
        # protect these requests, so let them through.
        return source != "null"
    netloc = urlsplit(source).netloc.lower()
    allowed = {request.headers.get("host", "").lower(), urlsplit(config.APP_URL).netloc.lower()}
    return netloc in allowed


class SecurityMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        rid = request.headers.get("x-request-id") or secrets.token_hex(8)
        token = observability.request_id.set(rid[:64])
        started = time.monotonic()
        path = request.url.path
        try:
            if not path.startswith(("/static", "/health")) and not allow("global_ip", client_ip(request)):
                response = PlainTextResponse("Too many requests. Please slow down.", status_code=429)
            elif (
                request.method in UNSAFE_METHODS
                and not path.startswith(CSRF_EXEMPT_PREFIXES)
                and not _same_origin(request)
            ):
                log.warning("csrf.blocked path=%s origin=%s", path, request.headers.get("origin"))
                response = PlainTextResponse("This form came from another site, so we didn't accept it.", status_code=403)
            else:
                response = await call_next(request)
        except Exception as exc:  # noqa: BLE001
            log.exception("Unhandled error on %s %s", request.method, path)
            observability.capture_exception(exc)
            response = _error_page(request, rid)

        response.headers["X-Request-ID"] = rid
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.headers.setdefault("Content-Security-Policy", CSP)
        if config.APP_URL.startswith("https"):
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if not path.startswith(("/static", "/health")):
            log.info(
                "%s %s %s %dms ip=%s",
                request.method, path, response.status_code, (time.monotonic() - started) * 1000, client_ip(request),
            )
        observability.request_id.reset(token)
        return response


def _error_page(request: Request, rid: str):
    if request.url.path.startswith("/api/") or "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"error": "Something went wrong on our side.", "request_id": rid}, status_code=500)
    return HTMLResponse(
        "<!doctype html><title>Something went wrong</title>"
        "<link rel='stylesheet' href='/static/style.css'>"
        "<main><section class='card narrow'><h1>Something went wrong</h1>"
        "<p>Sorry, that didn't work. We've been told about it. Please try again in a minute.</p>"
        f"<p class='note'>Reference: {rid}</p><p><a class='button' href='/'>Home</a></p></section></main>",
        status_code=500,
    )


def install(app: FastAPI) -> None:
    app.add_middleware(SecurityMiddleware)
