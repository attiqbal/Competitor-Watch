"""Background jobs: daily competitor checks and the weekly digest."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app import config, crawler, db, diff, emailer
from app.intel import dataforseo, digest as intel_digest, tracking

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
    "promotion": "Sales and offers",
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
    if old_pages:
        changes += tracking.extra_changes(old_pages, new_pages)
    tracking.record_prices(competitor_id, new_pages)

    if with_keywords and dataforseo.enabled():
        try:
            new_kw = dataforseo.ranked_keywords(crawler.domain_of(comp["url"]), limit=200)
            yours = intel_digest.your_context(comp["user_id"])["ranks"]
            changes += tracking.keyword_changes(db.latest_keywords(competitor_id), new_kw, yours)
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
    content = intel_digest.build(user, competitors, changes)
    stats = content["stats"]
    if not changes:
        subject = "Quiet week: no competitor changes"
    elif stats["important"]:
        subject = f"{stats['important']} competitor move{'s' if stats['important'] != 1 else ''} worth a look this week"
    else:
        subject = f"{len(changes)} competitor change{'s' if len(changes) != 1 else ''} this week"
    html = _templates.get_template("digest_email.html").render(
        app_name=config.APP_NAME,
        app_url=config.APP_URL,
        labels=CATEGORY_LABELS,
        date=datetime.now(timezone.utc).strftime("%-d %B %Y"),
        **content,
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
