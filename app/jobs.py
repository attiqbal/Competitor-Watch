"""Background jobs: daily competitor checks and the weekly digest."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app import analysis, backup, config, crawler, db, diff, emailer, plans, progress, tasks
from app.intel import ai_watch, dataforseo, digest as intel_digest, tracking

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
    plan = plans.for_user(db.get_user(comp["user_id"]))
    with_keywords = with_keywords and plan.keyword_tracking > 0
    old_pages = db.get_pages(competitor_id)
    try:
        new_pages = crawler.crawl_competitor(comp["url"], previous=old_pages, limit=plan.pages_per_competitor)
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
            new_kw = dataforseo.ranked_keywords(crawler.domain_of(comp["url"]), limit=plan.keyword_tracking)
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


def queue_check(competitor_id: int, with_keywords: bool = False, priority: int = 0) -> int | None:
    """Ask a background worker to check one competitor. Skipped if one is already queued."""
    return tasks.enqueue(
        "check_competitor",
        {"competitor_id": competitor_id, "with_keywords": with_keywords},
        dedupe_key=f"check:{competitor_id}",
        priority=priority,
    )


def _owners_plans() -> dict[int, plans.Plan]:
    return {u["id"]: plans.for_user(u) for u in db.all_users()}


def check_all(with_keywords: bool = False, daily: bool = False) -> int:
    """Queue a check of every competitor. With daily=True, only plans that include daily checks."""
    owner_plan = _owners_plans()
    count = 0
    for comp in db.list_competitors():
        plan = owner_plan.get(comp["user_id"], plans.PLANS["free"])
        if daily and not plan.daily_checks:
            continue
        if queue_check(comp["id"], with_keywords=with_keywords):
            count += 1
    return count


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
    try:
        results = progress.digest_section(user["id"])
    except Exception:  # noqa: BLE001 - the digest must still go out
        log.exception("Results section failed for user %s", user["id"])
        results = None
    ai_answers = None
    try:
        ai_answers = ai_watch.summary(user)
    except Exception as exc:  # noqa: BLE001 - the AI section is optional; never lose the digest over it
        log.info("AI-answer summary failed for user %s: %s", user["id"], exc)
    html = _templates.get_template("digest_email.html").render(
        ai_answers=ai_answers,
        results=results,
        app_name=config.APP_NAME,
        app_url=config.APP_URL,
        unsubscribe_url=_unsubscribe_url(user),
        labels=CATEGORY_LABELS,
        date=datetime.now(timezone.utc).strftime("%-d %B %Y"),
        **content,
    )
    return subject, html, [ch["id"] for ch in changes]


def _unsubscribe_url(user) -> str:
    from app import legal

    return legal.unsubscribe_url(user["id"])


def send_digest(user) -> int | None:
    built = build_digest(user)
    if built is None:
        return None
    subject, html, ids = built
    from app import legal

    emailed = bool(user["digest_enabled"]) and emailer.send(
        user["email"], subject, html, headers=legal.unsubscribe_headers(user["id"]))
    return db.save_digest(user["id"], subject, html, ids, emailed)


def digest_due(user, today: datetime | None = None) -> bool:
    """Weekly plans get every digest; Free gets the first one of each month."""
    if not user["digest_enabled"]:
        return False
    if plans.for_user(user).digest == "weekly":
        return True
    return (today or datetime.now(timezone.utc)).day <= 7


def daily() -> None:
    """Daily: check competitors on plans with daily checks."""
    log.info("Daily check queued for %d competitors", check_all(daily=True))


def weekly_refresh() -> None:
    """The night before digests: check every competitor, with Google rankings, and ask AI the buyer questions."""
    log.info("Weekly refresh queued for %d competitors", check_all(with_keywords=True))
    n = 0
    for user in db.all_users():
        if progress.recheck_due(user) and tasks.enqueue("site_recheck", {"user_id": user["id"]}, dedupe_key=f"recheck:{user['id']}"):
            n += 1
    log.info("Results re-check queued for %d sites", n)
    log.info("AI-answer checks queued for %d users", queue_ai_checks())
    log.info("AI-search measurement queued for %d users", queue_measurements())


def queue_measurements() -> int:
    """Weekly snapshot of AI-referred visits and sales, Search Console and Bing for everyone who connected one."""
    from app.fixes import store as fix_store
    from app.measure import store as measure_store

    ids = set(measure_store.users_with_connections())
    ids |= {u["id"] for u in db.all_users() if fix_store.connection_for(u["id"])}
    return sum(1 for uid in ids if tasks.enqueue("measure_refresh", {"user_id": uid}, dedupe_key=f"measure:{uid}"))


def queue_ai_checks() -> int:
    """One AI-answer check per user whose plan includes it and who has a site to track."""
    if not dataforseo.enabled():
        return 0
    count = 0
    for user in db.all_users():
        if ai_watch.question_limit(user) and (user["store_url"] or db.list_reports(user["id"])):
            if tasks.enqueue("ai_watch", {"user_id": user["id"]}, dedupe_key=f"ai_watch:{user['id']}"):
                count += 1
    return count


def weekly() -> None:
    """Digest morning: one digest job per user who is due one."""
    for user in db.all_users():
        if digest_due(user):
            tasks.enqueue("send_digest", {"user_id": user["id"]}, dedupe_key=f"digest:{user['id']}")


def maintenance() -> None:
    """Nightly housekeeping: database backup, old job records, stuck jobs."""
    backup.run()
    tasks.prune(days=30)
    from app.measure import store as measure_store

    measure_store.prune()
    db.prune_anonymous_reports(config.ANON_REPORT_DAYS)
    tasks.requeue_stale()


# ---------- background job handlers ----------


@tasks.handler("check_competitor")
def _job_check(payload: dict) -> None:
    check_competitor(int(payload["competitor_id"]), with_keywords=bool(payload.get("with_keywords")))


@tasks.handler("send_digest")
def _job_digest(payload: dict) -> None:
    user = db.get_user(int(payload["user_id"]))
    if user is not None:
        send_digest(user)


@tasks.handler("ai_watch")
def _job_ai_watch(payload: dict) -> None:
    user = db.get_user(int(payload["user_id"]))
    if user is not None:
        ai_watch.run(user)


@tasks.handler("measure_refresh")
def _job_measure_refresh(payload: dict) -> None:
    from app.measure import service

    user = db.get_user(int(payload["user_id"]))
    if user is not None:
        service.refresh_all(user)


@tasks.handler("site_recheck")
def _job_site_recheck(payload: dict) -> None:
    progress.recheck_site(int(payload["user_id"]))


@tasks.handler("rank_check")
def _job_rank_check(payload: dict) -> None:
    progress.run_rank_check(int(payload["user_id"]))


@tasks.handler("rank_collect")
def _job_rank_collect(payload: dict) -> None:
    progress.collect_ranks(int(payload["user_id"]))


@tasks.handler("analysis")
def _job_analysis(payload: dict) -> None:
    analysis.run(payload["token"], payload["url"], payload.get("manual") or [],
                 removed=payload.get("removed") or [], confirmed=bool(payload.get("confirmed")))


def start_scheduler():
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger

    # The scheduler only queues work; the job workers (app/tasks.py) do it, with retries.
    sched = BackgroundScheduler(timezone=config.TIMEZONE)
    days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    eve = days[(days.index(config.DIGEST_DAY) - 1) % 7] if config.DIGEST_DAY in days else "sun"
    opts = {"max_instances": 1, "coalesce": True, "misfire_grace_time": 3600}
    sched.add_job(daily, CronTrigger(hour=config.CHECK_HOUR, minute=0), id="daily_check", **opts)
    sched.add_job(weekly_refresh, CronTrigger(day_of_week=eve, hour=config.WEEKLY_CHECK_HOUR, minute=0), id="weekly_refresh", **opts)
    sched.add_job(weekly, CronTrigger(day_of_week=config.DIGEST_DAY, hour=config.DIGEST_HOUR, minute=0), id="weekly_digest", **opts)
    sched.add_job(maintenance, CronTrigger(hour=config.MAINTENANCE_HOUR, minute=30), id="maintenance", **opts)
    sched.start()
    log.info(
        "Scheduler started: daily check %02d:00, weekly refresh %s %02d:00, digest %s %02d:00 (%s)",
        config.CHECK_HOUR, eve, config.WEEKLY_CHECK_HOUR, config.DIGEST_DAY, config.DIGEST_HOUR, config.TIMEZONE,
    )
    return sched
