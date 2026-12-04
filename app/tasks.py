"""A small background job queue stored in the SQLite database.

Why not Redis/Celery: one process and one database file is all this app needs for
its first few thousand users. Jobs survive restarts and deploys (they live in the
`jobs` table), failed jobs retry with a growing delay, and the admin page shows
what ran and what failed.

Use it like this:

    from app import tasks

    @tasks.handler("send_digest")
    def _send(payload): ...

    tasks.enqueue("send_digest", {"user_id": 3}, dedupe_key="digest:3")

Worker threads (JOB_WORKERS, default 2) start with the app. Tests call
`tasks.run_pending()` to run whatever is queued, in the test's own thread.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from app import config, db

log = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any]], Any]
_handlers: dict[str, Handler] = {}
_stop = threading.Event()
_wake = threading.Event()
_threads: list[threading.Thread] = []
_claim_lock = threading.Lock()

WORKERS = int(config.env("JOB_WORKERS", "2"))
POLL_SECONDS = float(config.env("JOB_POLL_SECONDS", "2"))
# How long a job may sit in "running" before we assume its worker died.
STALE_MINUTES = int(config.env("JOB_STALE_MINUTES", "30"))


def handler(kind: str) -> Callable[[Handler], Handler]:
    def register(fn: Handler) -> Handler:
        _handlers[kind] = fn
        return fn

    return register


def _ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def enqueue(
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    delay_seconds: float = 0,
    dedupe_key: str | None = None,
    max_attempts: int = 3,
    priority: int = 0,
) -> int | None:
    """Queue a job. With dedupe_key, a job already waiting or running with the same key wins
    and this returns None."""
    now = datetime.now(timezone.utc)
    with db.session() as conn:
        try:
            cur = conn.execute(
                """INSERT INTO jobs (kind, payload, run_at, dedupe_key, max_attempts, priority, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (kind, json.dumps(payload or {}), _ts(now + timedelta(seconds=delay_seconds)),
                 dedupe_key, max_attempts, priority, _ts(now)),
            )
        except Exception as exc:  # sqlite3.IntegrityError from the dedupe index
            if dedupe_key and "UNIQUE" in str(exc).upper():
                return None
            raise
        job_id = cur.lastrowid
    _wake.set()
    return job_id


INTERACTIVE = 5  # priority of jobs a person is waiting for (a report, "check now")


def _claim(min_priority: int = 0) -> dict | None:
    now = _ts(datetime.now(timezone.utc))
    with _claim_lock, db.session() as conn:
        row = conn.execute(
            "SELECT * FROM jobs WHERE status = 'queued' AND run_at <= ? AND priority >= ? "
            "ORDER BY priority DESC, run_at, id LIMIT 1",
            (now, min_priority),
        ).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE jobs SET status = 'running', attempts = attempts + 1, started_at = ? WHERE id = ? AND status = 'queued'",
            (now, row["id"]),
        )
        return dict(row) | {"attempts": row["attempts"] + 1}


def _finish(job: dict, error: str | None) -> None:
    now = datetime.now(timezone.utc)
    with db.session() as conn:
        if error is None:
            conn.execute("UPDATE jobs SET status = 'done', finished_at = ?, last_error = NULL WHERE id = ?", (_ts(now), job["id"]))
        elif job["attempts"] < job["max_attempts"]:
            retry_at = now + timedelta(seconds=60 * 4 ** (job["attempts"] - 1))  # 1, 4, 16 minutes...
            conn.execute(
                "UPDATE jobs SET status = 'queued', run_at = ?, last_error = ? WHERE id = ?",
                (_ts(retry_at), error[-4000:], job["id"]),
            )
        else:
            conn.execute(
                "UPDATE jobs SET status = 'failed', finished_at = ?, last_error = ? WHERE id = ?",
                (_ts(now), error[-4000:], job["id"]),
            )


def run_one(min_priority: int = 0) -> bool:
    """Run the next due job, if any. Returns False when nothing was due."""
    job = _claim(min_priority)
    if job is None:
        return False
    fn = _handlers.get(job["kind"])
    started = time.monotonic()
    if fn is None:
        _finish(job | {"attempts": job["max_attempts"]}, f"No handler for job kind {job['kind']!r}")
        log.error("job.unknown kind=%s id=%s", job["kind"], job["id"])
        return True
    try:
        fn(json.loads(job["payload"] or "{}"))
    except Exception as exc:  # noqa: BLE001 - a job failure must never kill the worker
        _finish(job, "".join(traceback.format_exception(exc)))
        log.warning("job.failed kind=%s id=%s attempt=%s error=%s", job["kind"], job["id"], job["attempts"], exc)
        from app import observability

        observability.capture_exception(exc)
    else:
        _finish(job, None)
        log.info("job.done kind=%s id=%s ms=%d", job["kind"], job["id"], (time.monotonic() - started) * 1000)
    return True


def run_pending(limit: int = 1000) -> int:
    """Run every job that is due now, in this thread. Used by tests and the CLI."""
    count = 0
    while count < limit and run_one():
        count += 1
    return count


def requeue_stale(everything: bool = False) -> int:
    """Put jobs back in the queue if their worker died mid-run (e.g. during a deploy).
    At startup nothing can really be running yet, so `everything=True` requeues them all."""
    cutoff = _ts(datetime.now(timezone.utc) - timedelta(minutes=STALE_MINUTES))
    with db.session() as conn:
        cur = conn.execute(
            "UPDATE jobs SET status = 'queued', last_error = 'Restarted after the app stopped mid-job' "
            "WHERE status = 'running' AND (? OR started_at IS NULL OR started_at <= ?)",
            (1 if everything else 0, cutoff),
        )
        return cur.rowcount


def prune(days: int = 30) -> int:
    cutoff = _ts(datetime.now(timezone.utc) - timedelta(days=days))
    with db.session() as conn:
        return conn.execute("DELETE FROM jobs WHERE status IN ('done', 'failed') AND created_at < ?", (cutoff,)).rowcount


def _loop(min_priority: int = 0) -> None:
    while not _stop.is_set():
        try:
            if run_one(min_priority):
                continue
        except Exception:  # noqa: BLE001
            log.exception("job worker error")
        _wake.wait(POLL_SECONDS)
        _wake.clear()


def start_workers(count: int | None = None) -> None:
    if _threads:
        return
    requeue_stale(everything=True)
    _stop.clear()
    # One worker only takes jobs someone is waiting for, so a report never queues
    # behind the nightly competitor checks.
    specs = [("job-worker-interactive", INTERACTIVE)] + [(f"job-worker-{i}", 0) for i in range(count or WORKERS)]
    for name, min_priority in specs:
        t = threading.Thread(target=_loop, args=(min_priority,), name=name, daemon=True)
        t.start()
        _threads.append(t)
    log.info("Started %d job worker(s)", len(_threads))


def stop_workers(timeout: float = 5) -> None:
    _stop.set()
    _wake.set()
    for t in _threads:
        t.join(timeout)
    _threads.clear()


def stats() -> dict[str, int]:
    with db.session() as conn:
        rows = conn.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall()
    return {r[0]: r[1] for r in rows}


def recent(limit: int = 50, status: str | None = None) -> list[dict]:
    with db.session() as conn:
        if status:
            rows = conn.execute("SELECT * FROM jobs WHERE status = ? ORDER BY id DESC LIMIT ?", (status, limit)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]
