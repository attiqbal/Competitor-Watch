"""Polite fetching, shared by the competitor crawler (app/crawler.py) and the SEO audit (app/seo/audit.py).

We always say who we are (CompetitorWatchBot, with a link to /bot) and never pretend to be a browser.
On top of that, this module:

- paces requests per host across the whole process: one request at a time per host, a gap between
  requests, a gap that doubles when the site answers 429/503 (or longer if it sends Retry-After) and
  shrinks again slowly once requests succeed. After repeated refusals the host "cools down", and
  callers skip optional requests instead of hammering it;
- remembers recent answers for a few minutes, so the crawler and the SEO audit don't both download the
  same home page, robots.txt and sitemap in one report;
- signs requests where the site owner has allowed it:
    * Shopify "crawler access" signatures. A store owner creates them in Shopify admin
      (Online Store > Preferences > Crawler access) for one domain; we send them only to that exact domain,
      and only on reports run for the account that saved them (see `run_scope`).
      Operators can also set CRAWL_SIGNATURES for their own stores (JSON, see .env.example).
    * Our own Web Bot Auth signature (IETF draft-meunier-web-bot-auth-architecture), when
      WEB_BOT_AUTH_KEY is set. The public key is served at /.well-known/http-message-signatures-directory.
      Shopify gives signed bots higher limits only once the bot is registered with them (see SETUP.md).

Shopify's policy (shopify.dev changelog, May 2026): bots that don't sign requests get the strictest rate
limits on store pages. That, not our headers or speed, is why product pages answer 429 to us while a
one-off curl gets through.
"""

from __future__ import annotations

import base64
import contextlib
import contextvars
import hashlib
import json
import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx

from app import config

log = logging.getLogger(__name__)

REFUSED = (429, 503)
MAX_DELAY = 20.0           # slowest pace per host, seconds between requests
BACKOFF_MIN = 3.0          # gap after the first 429/503
MAX_RETRY_AFTER = 120.0    # longest Retry-After we wait for
COOLDOWN_AFTER = 3         # this many refusals in a row: treat the host as refusing for a while
COOLDOWN_SECONDS = 300.0   # how long we leave a refusing host alone
MAX_INLINE_WAIT = 15.0     # a longer Retry-After isn't waited out page by page: the caller moves on
CACHE_TTL = 600.0
CACHE_MAX = 400
ACCEPT_HTML = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


# ---------------- per-host pacing ----------------

@dataclass
class HostState:
    delay: float
    next_at: float = 0.0
    refusals_in_row: dict[str, int] = field(default_factory=dict)   # per section of the site
    refused_total: int = 0
    cooldown_until: dict[str, float] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)


_hosts: dict[str, HostState] = {}
_hosts_lock = threading.Lock()


def host_key(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def host_state(url: str) -> HostState:
    key = host_key(url)
    with _hosts_lock:
        st = _hosts.get(key)
        if st is None:
            st = _hosts[key] = HostState(delay=config.CRAWL_DELAY_SECONDS)
        return st


def section(url: str) -> str:
    """The part of a site a refusal applies to: the first path segment (Shopify limits /products/ pages
    hard while the home page, collections and sitemaps stay open), or "" for top-level pages."""
    path = urlparse(url).path.strip("/")
    return path.split("/", 1)[0] if "/" in path else ""


def retry_after_seconds(resp: httpx.Response) -> float:
    try:
        return max(0.0, float(resp.headers.get("retry-after", "")))
    except ValueError:
        return 0.0


def record(url: str, status: int, retry_after: float = 0.0) -> None:
    """Adjust the host's pace after an answer: slow down on 429/503, speed up gently on success."""
    st = host_state(url)
    now = time.monotonic()
    if status in REFUSED:
        sec = section(url)
        st.refusals_in_row[sec] = st.refusals_in_row.get(sec, 0) + 1
        st.refused_total += 1
        st.delay = min(MAX_DELAY, max(st.delay * 2, BACKOFF_MIN))
        st.next_at = max(st.next_at, now + max(min(retry_after, MAX_RETRY_AFTER), st.delay))
        if st.refusals_in_row[sec] >= COOLDOWN_AFTER:
            st.cooldown_until[sec] = now + max(COOLDOWN_SECONDS, min(retry_after, MAX_RETRY_AFTER))
            log.info("%s keeps refusing us on /%s (%s in a row): leaving those pages alone for a while",
                     host_key(url), sec, st.refusals_in_row[sec])
    else:
        st.refusals_in_row[section(url)] = 0
        st.delay = max(config.CRAWL_DELAY_SECONDS, st.delay * 0.85)


def cooling_down(url: str) -> bool:
    """True while the part of a site that keeps refusing us (e.g. its /products/ pages) is being left alone."""
    return host_state(url).cooldown_until.get(section(url), 0.0) > time.monotonic()


@contextlib.contextmanager
def slot(url: str, min_gap: float | None = None):
    """One request at a time per host, with the host's current gap before it."""
    st = host_state(url)
    with st.lock:
        gap = max(st.delay, min_gap or 0.0)
        wait = st.next_at - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            yield st
        finally:
            st.next_at = max(st.next_at, time.monotonic() + gap)


# ---------------- short-lived answer cache ----------------

_cache: dict[tuple[str, str], tuple[float, httpx.Response]] = {}
_cache_lock = threading.Lock()


def _cache_get(url: str, accept: str) -> httpx.Response | None:
    with _cache_lock:
        hit = _cache.get((url, accept))
        if hit and time.monotonic() - hit[0] < CACHE_TTL:
            return hit[1]
        return None


def _cache_put(url: str, accept: str, resp: httpx.Response) -> None:
    with _cache_lock:
        if len(_cache) >= CACHE_MAX:
            for k in sorted(_cache, key=lambda k: _cache[k][0])[: CACHE_MAX // 4]:
                _cache.pop(k, None)
        _cache[(url, accept)] = (time.monotonic(), resp)


def clear_state() -> None:
    """Forget pacing and cached answers (tests)."""
    with _hosts_lock:
        _hosts.clear()
    with _cache_lock:
        _cache.clear()


# ---------------- signatures ----------------

# Settings for the current report run: store owners' Shopify signatures {exact host: (input, signature)}
# and whether answers may be reused from the short-lived cache.
_run: contextvars.ContextVar[dict | None] = contextvars.ContextVar("fetch_run", default=None)
SHOPIFY_AGENT = '"https://shopify.com"'


def _env_signatures() -> dict[str, tuple[str, str]]:
    raw = config.env("CRAWL_SIGNATURES")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return {h.lower(): (v["signature_input"], v["signature"]) for h, v in data.items()}
    except (ValueError, KeyError, TypeError, AttributeError):
        log.warning("CRAWL_SIGNATURES is not valid JSON of {host: {signature_input, signature}}; ignoring it")
        return {}


@contextlib.contextmanager
def run_scope(signatures: dict[str, tuple[str, str]] | None = None, cache: bool = True):
    """Settings for one report: the account's own store signatures, and the answer cache (so the crawler
    and the SEO audit share one download of each page). Worker threads need `in_context` to see them."""
    token = _run.set({"signatures": {h.lower(): v for h, v in (signatures or {}).items()}, "cache": cache})
    try:
        yield
    finally:
        _run.reset(token)


def _cache_on() -> bool:
    return bool((_run.get() or {}).get("cache"))


def in_context(fn):
    """Wrap fn so it runs with the caller's run settings when handed to a thread pool."""
    ctx = contextvars.copy_context()

    def run(*a, **kw):
        return ctx.copy().run(fn, *a, **kw)
    return run


def owner_signature(host: str) -> tuple[str, str] | None:
    host = host.lower()
    sigs = (_run.get() or {}).get("signatures") or {}
    return sigs.get(host) or _env_signatures().get(host)


def signature_expiry(signature_input: str) -> int | None:
    """Unix time a signature expires, from the `expires=` parameter of Signature-Input."""
    for part in signature_input.split(";"):
        k, _, v = part.strip().partition("=")
        if k == "expires":
            try:
                return int(v.strip('"'))
            except ValueError:
                return None
    return None


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class BotKey:
    """Our Ed25519 Web Bot Auth key, from WEB_BOT_AUTH_KEY (base64url of the 32-byte private seed)."""

    def __init__(self, seed_b64: str):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        seed = base64.urlsafe_b64decode(seed_b64 + "=" * (-len(seed_b64) % 4))
        self._key = Ed25519PrivateKey.from_private_bytes(seed)
        self.public = self._key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.jwk = {"kty": "OKP", "crv": "Ed25519", "x": _b64url(self.public)}
        # RFC 7638 thumbprint: SHA-256 of the required members in lexicographic order, no spaces.
        canonical = json.dumps({"crv": "Ed25519", "kty": "OKP", "x": self.jwk["x"]}, separators=(",", ":"))
        self.keyid = _b64url(hashlib.sha256(canonical.encode()).digest())

    def sign_headers(self, authority: str, agent: str | None, tag: str = "web-bot-auth",
                     now: int | None = None, ttl: int = 60) -> dict[str, str]:
        """RFC 9421 signature over @authority (and signature-agent when given)."""
        created = int(now if now is not None else time.time())
        components = ['"@authority"'] + (['"signature-agent"'] if agent else [])
        params = (f"({' '.join(components)});created={created};expires={created + ttl};"
                  f'keyid="{self.keyid}";alg="ed25519";nonce="{_b64url(secrets.token_bytes(32))}";tag="{tag}"')
        lines = [f'"@authority": {authority}']
        if agent:
            lines.append(f'"signature-agent": {agent}')
        lines.append(f'"@signature-params": {params}')
        sig = self._key.sign("\n".join(lines).encode())
        out = {"Signature-Input": f"sig1={params}", "Signature": f"sig1=:{base64.b64encode(sig).decode()}:"}
        if agent:
            out["Signature-Agent"] = agent
        return out


_bot_key: BotKey | None = None
_bot_key_loaded = False


def bot_key() -> BotKey | None:
    global _bot_key, _bot_key_loaded
    if not _bot_key_loaded:
        _bot_key_loaded = True
        _bot_key = None
        seed = config.env("WEB_BOT_AUTH_KEY")
        if seed:
            try:
                _bot_key = BotKey(seed)
            except Exception as exc:  # noqa: BLE001
                log.warning("WEB_BOT_AUTH_KEY is set but unusable (%s); requests won't be signed", exc)
    return _bot_key


def agent_url() -> str:
    return '"' + config.APP_URL + '"'


def signing_headers(url: str) -> tuple[dict[str, str], str | None]:
    """Extra headers for a request to url, and which signature they carry ("owner", "bot" or None)."""
    host = urlparse(url).netloc.lower()
    own = owner_signature(host)
    if own:
        return {"Signature-Input": own[0], "Signature": own[1], "Signature-Agent": SHOPIFY_AGENT}, "owner"
    key = bot_key()
    if key and config.APP_URL.startswith("https://"):
        return key.sign_headers(host, agent_url()), "bot"
    return {}, None


def _sign_hook(request: httpx.Request) -> None:
    # Runs for every request, redirects included, so a signature always matches the host it goes to.
    for h in ("Signature-Input", "Signature", "Signature-Agent"):
        request.headers.pop(h, None)
    extra, _kind = signing_headers(str(request.url))
    request.headers.update(extra)


def make_client(timeout: float = 20, accept: str = ACCEPT_HTML, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """An HTTP client that names our bot and signs requests where allowed."""
    return httpx.Client(
        transport=transport,
        headers={"User-Agent": config.USER_AGENT, "Accept": accept, "Accept-Language": "en-GB,en;q=0.8"},
        follow_redirects=True,
        timeout=timeout,
        event_hooks={"request": [_sign_hook]},
    )


def polite_get(client: httpx.Client, url: str, *, retries: int = 2, use_cache: bool = True,
               min_gap: float | None = None, **kw) -> httpx.Response:
    """GET with per-host pacing, back-off on 429/503 (Retry-After honoured) and a short-lived cache.

    Retries stop early once the host is cooling down. Raises httpx.HTTPError on network failure."""
    accept = client.headers.get("accept", "")
    use_cache = use_cache and not kw and _cache_on()
    if use_cache:
        hit = _cache_get(url, accept)
        if hit is not None:
            return hit
    if cooling_down(url):
        # The store keeps refusing us: don't send it another request until the pause is over.
        left = int(host_state(url).cooldown_until.get(section(url), 0.0) - time.monotonic()) + 1
        return httpx.Response(429, headers={"retry-after": str(left), "x-cw-not-sent": "cooling-down"},
                              request=httpx.Request("GET", url), text="not sent: site is refusing our crawler")
    resp = None
    for attempt in range(retries + 1):
        with slot(url, min_gap):
            resp = client.get(url, **kw)
        record(url, resp.status_code, retry_after_seconds(resp))
        if (resp.status_code not in REFUSED or attempt == retries or cooling_down(url)
                or retry_after_seconds(resp) > MAX_INLINE_WAIT):
            break
    assert resp is not None
    if use_cache and resp.status_code < 400:
        _cache_put(url, accept, resp)
    return resp
