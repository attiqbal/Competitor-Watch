"""Background jobs: daily competitor checks and the weekly digest."""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timezone

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app import ai, config, crawler, db, diff, emailer, seo

log = logging.getLogger(__name__)

_templates = Environment(
    loader=FileSystemLoader(str(__import__("pathlib").Path(__file__).parent / "templates")),
    autoescape=select_autoescape(["html"]),
)

CATEGORY_LABELS = {
    "price": "Price changes",
    "product": "Product changes",
    "page": "Page changes",
    "seo": "SEO changes",
    "keywords": "Google ranking changes",
}


def check_competitor(competitor_id: int, with_keywords: bool = False) -> int:
    """Read one competitor's pages, record changes. Returns the number of changes found."""
    comp = db.get_competitor(competitor_id)
    if comp is None:
        return 0
    old_pages = db.get_pages(competitor_id)
    try:
        new_pages = crawler.crawl_competitor(comp["url"], previous=old_pages)
    except Exception as exc:  # noqa: BLE001
        log.info("Check failed for %s: %s", comp["url"], exc)
        db.mark_checked(competitor_id, str(exc))
        return 0

    changes = diff.compare(old_pages, new_pages, first_run=not old_pages)

    if with_keywords and seo.enabled():
        try:
            new_kw = seo.ranked_keywords(crawler.domain_of(comp["url"]), limit=200)
            changes += seo.keyword_changes(db.latest_keywords(competitor_id), new_kw)
            db.save_keywords(competitor_id, new_kw)
        except Exception as exc:  # noqa: BLE001
            log.info("Keyword check failed for %s: %s", comp["url"], exc)

    db.add_changes(competitor_id, changes)
    for url, page in new_pages.items():
        db.save_page(competitor_id, url, page["kind"], page["snapshot"])
    for url in set(old_pages) - set(new_pages):
        db.delete_page(competitor_id, url)
    db.mark_checked(competitor_id, None)
    return len(changes)


def check_all(with_keywords: bool = False) -> None:
    for comp in db.list_competitors():
        check_competitor(comp["id"], with_keywords=with_keywords)


def build_digest(user) -> tuple[str, str, list[int]] | None:
    """Return (subject, html, change_ids) for a user's pending changes, or None if no competitors."""
    competitors = db.list_competitors(user["id"])
    if not competitors:
        return None
    changes = db.pending_changes(user["id"])
    by_comp: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    plain: dict[str, list[str]] = defaultdict(list)
    for ch in changes:
        by_comp[ch["competitor_name"]][ch["category"]].append(ch)
        plain[ch["competitor_name"]].append(ch["summary"])
    ai_text = ai.explain_changes(user["store_name"], dict(plain))
    notes = {c["name"]: c for c in ai_text.get("competitors", [])}
    quiet = [c["name"] for c in competitors if c["name"] not in by_comp]
    subject = (
        f"{len(changes)} competitor change{'s' if len(changes) != 1 else ''} this week"
        if changes
        else "Quiet week: no competitor changes"
    )
    html = _templates.get_template("digest_email.html").render(
        app_name=config.APP_NAME,
        app_url=config.APP_URL,
        intro=ai_text.get("intro", ""),
        by_comp={k: dict(v) for k, v in by_comp.items()},
        notes=notes,
        quiet=quiet,
        labels=CATEGORY_LABELS,
        date=datetime.now(timezone.utc).strftime("%-d %B %Y"),
    )
    return subject, html, [ch["id"] for ch in changes]


def send_digest(user) -> int | None:
    built = build_digest(user)
    if built is None:
        return None
    subject, html, ids = built
    emailed = bool(user["digest_enabled"]) and emailer.send(user["email"], subject, html)
    return db.save_digest(user["id"], subject, html, ids, emailed)


def weekly() -> None:
    """Fresh check with keyword rankings, then one digest per user."""
    check_all(with_keywords=True)
    for user in db.all_users():
        try:
            send_digest(user)
        except Exception:  # noqa: BLE001
            log.exception("Digest failed for user %s", user["id"])


def start_scheduler():
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger

    sched = BackgroundScheduler(timezone=config.TIMEZONE)
    sched.add_job(check_all, CronTrigger(hour=config.CHECK_HOUR, minute=0), id="daily_check", max_instances=1, coalesce=True)
    sched.add_job(weekly, CronTrigger(day_of_week=config.DIGEST_DAY, hour=config.DIGEST_HOUR, minute=0), id="weekly_digest", max_instances=1, coalesce=True)
    sched.start()
    log.info("Scheduler started: daily check %02d:00, digest %s %02d:00 (%s)", config.CHECK_HOUR, config.DIGEST_DAY, config.DIGEST_HOUR, config.TIMEZONE)
    return sched
