"""Versioned schema changes for the SQLite database.

`db.SCHEMA` creates the base tables with CREATE TABLE IF NOT EXISTS. Anything that
changes an existing table (a new column, an index, a data fix) goes here as a new
numbered step, so every copy of the database ends up in the same shape.

Rules:
- Never edit or reorder a step once it has shipped. Add a new one at the end.
- Each step runs once, inside a transaction, and bumps PRAGMA user_version.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Callable

log = logging.getLogger(__name__)


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def add_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    """ALTER TABLE ... ADD COLUMN, skipped if the column is already there."""
    if column not in _columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _script(conn: sqlite3.Connection, sql: str) -> None:
    """Run several statements without executescript (which would commit mid-step)."""
    without_comments = "\n".join(line.split("--", 1)[0] for line in sql.splitlines())
    for stmt in without_comments.split(";"):
        if stmt.strip():
            conn.execute(stmt)


def _m1_accounts_and_billing(conn: sqlite3.Connection) -> None:
    add_column(conn, "users", "plan", "TEXT NOT NULL DEFAULT 'free'")
    add_column(conn, "users", "stripe_customer_id", "TEXT")
    add_column(conn, "users", "stripe_subscription_id", "TEXT")
    add_column(conn, "users", "subscription_status", "TEXT")       # trialing | active | past_due | canceled ...
    add_column(conn, "users", "current_period_end", "TEXT")
    add_column(conn, "users", "trial_used", "INTEGER NOT NULL DEFAULT 0")
    add_column(conn, "users", "session_version", "INTEGER NOT NULL DEFAULT 1")
    add_column(conn, "users", "last_login_at", "TEXT")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_stripe_customer ON users (stripe_customer_id)")
    _script(conn,
        """
        -- Sign-in links are single use: we remember each one once it has been used.
        CREATE TABLE IF NOT EXISTS used_login_tokens (
            token_hash TEXT PRIMARY KEY,
            used_at TEXT NOT NULL
        );
        -- Stripe sends each event at least once; this makes handling idempotent.
        CREATE TABLE IF NOT EXISTS stripe_events (
            id TEXT PRIMARY KEY,
            type TEXT NOT NULL,
            received_at TEXT NOT NULL
        );
        """
    )


def _m2_jobs(conn: sqlite3.Connection) -> None:
    _script(conn,
        """
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'queued',   -- queued | running | done | failed
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            priority INTEGER NOT NULL DEFAULT 0,    -- higher runs first; >= 5 is someone waiting

            run_at TEXT NOT NULL,
            dedupe_key TEXT,
            last_error TEXT,
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_jobs_ready ON jobs (status, priority, run_at);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_dedupe ON jobs (dedupe_key)
            WHERE dedupe_key IS NOT NULL AND status IN ('queued', 'running');
        """
    )


def _m3_report_owner_ip(conn: sqlite3.Connection) -> None:
    # Lets us limit free reports per visitor and per account each month.
    add_column(conn, "reports", "client_ip", "TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_user_created ON reports (user_id, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_ip_created ON reports (client_ip, created_at)")


def _m4_crawl_signatures(conn: sqlite3.Connection) -> None:
    # Shopify crawler-access signatures a store owner saved for their own store (app/crawl_access.py).
    _script(conn,
        """
        CREATE TABLE IF NOT EXISTS crawl_signatures (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            host TEXT NOT NULL,
            signature_input TEXT NOT NULL,
            signature TEXT NOT NULL,
            expires_at INTEGER,
            created_at TEXT NOT NULL,
            UNIQUE (user_id, host)
        );
        """
    )


MIGRATIONS: list[Callable[[sqlite3.Connection], None]] = [
    _m1_accounts_and_billing,
    _m2_jobs,
    _m3_report_owner_ip,
    _m4_crawl_signatures,
]


def run(conn: sqlite3.Connection) -> int:
    """Apply any steps this database hasn't had yet. Returns the new version."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    for number, step in enumerate(MIGRATIONS, start=1):
        if number <= version:
            continue
        log.info("Applying database migration %s (%s)", number, step.__name__)
        conn.execute("BEGIN")
        try:
            step(conn)
            conn.execute(f"PRAGMA user_version = {number}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        version = number
    return version
