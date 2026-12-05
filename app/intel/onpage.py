"""Fallback reader for pages a store refuses to show our crawler (Shopify's bot rate limits).

When a page still answers 429/503 after we've backed off, we ask DataForSEO's On-Page crawler
(user agent "RSiteAuditor") to fetch it: on_page/instant_pages with store_raw_html, then the free
on_page/raw_html call for the HTML. About $0.00015 a page (measured 4 Dec 2026), within the daily
DataForSEO budget. Every page read this way is labelled in the report: it was fetched by DataForSEO,
not by us, so its HTTP status and headers are theirs.

Only runs with live DataForSEO data (not demo or off): there is no sample HTML to fall back on.
"""

from __future__ import annotations

import logging
import threading

from app import config
from app.intel import dataforseo

log = logging.getLogger(__name__)

SOURCE = "dataforseo_onpage"
LABEL = "Read through DataForSEO's crawler, because the store rate-limited ours"

_count_lock = threading.Lock()
_used: dict[str, int] = {}


def available() -> bool:
    return dataforseo.mode() == "live" and config.env("ONPAGE_FALLBACK", "1") != "0"


def max_pages_per_site() -> int:
    return int(config.env("ONPAGE_FALLBACK_MAX_PAGES", "12"))


def _take(host: str) -> bool:
    """Per-site cap so one huge shop can't spend the budget. Resets when the process restarts or via reset()."""
    with _count_lock:
        n = _used.get(host, 0)
        if n >= max_pages_per_site():
            return False
        _used[host] = n + 1
        return True


def reset() -> None:
    with _count_lock:
        _used.clear()


def _first(items):
    if isinstance(items, list):
        return items[0] if items else {}
    return items or {}


AGENT = "RSiteAuditor"  # DataForSEO On-Page's crawler


def fetch_html(url: str, robots=None) -> dict | None:
    """{"url", "status", "html", "source", "label"} for a page DataForSEO could read, else None.

    `robots` is the site's parsed robots.txt (app.seo.robots.GoogleRobots): if it shuts out our bot or
    DataForSEO's, we don't ask."""
    if not available():
        return None
    if robots is not None and not (robots.can_fetch(config.USER_AGENT, url) and robots.can_fetch(AGENT, url)):
        log.info("robots.txt shuts out %s or CompetitorWatchBot for %s: no fallback", AGENT, url)
        return None
    host = dataforseo.clean_domain(url)
    if not _take(host):
        log.info("On-Page fallback cap reached for %s", host)
        return None
    try:
        res = dataforseo.call(
            "on_page/instant_pages",
            {"url": url, "store_raw_html": True, "accept_language": "en-GB", "enable_javascript": False},
            ttl=dataforseo.LIVE_TTL,
        )
        item = _first(res.get("items"))
        status = item.get("status_code")
        task_id = res.get("_task_id")
        if not status or status >= 400 or not task_id:
            log.info("On-Page fallback couldn't read %s (status %s)", url, status)
            return None
        raw = dataforseo.call("on_page/raw_html", {"id": task_id}, ttl=dataforseo.LIVE_TTL)
        html = _first(raw.get("items")).get("html") or ""
    except dataforseo.BudgetExceeded:
        log.info("On-Page fallback skipped for %s: daily DataForSEO budget used", url)
        return None
    except dataforseo.DataForSEOError as exc:
        log.info("On-Page fallback failed for %s: %s", url, exc)
        return None
    if not html.strip():
        return None
    return {"url": url, "status": status, "html": html, "source": SOURCE, "label": LABEL}
