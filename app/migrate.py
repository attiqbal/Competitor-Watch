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


def _m4_fixes(conn: sqlite3.Connection) -> None:
    """One-click fixes (app/fixes/): connected Shopify stores, fix drafts with before/after, and
    "done for you" requests."""
    _script(conn,
        """
        CREATE TABLE IF NOT EXISTS shop_connections (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            shop TEXT NOT NULL,                      -- example.myshopify.com
            access_token TEXT NOT NULL,              -- encrypted (app/fixes/secrets.py)
            access_expires_at TEXT,                  -- expiring offline token: about an hour
            refresh_token TEXT,                      -- encrypted; about 90 days
            refresh_expires_at TEXT,
            scopes TEXT NOT NULL DEFAULT '',
            shop_name TEXT,
            primary_url TEXT,
            currency TEXT,
            store_facts TEXT NOT NULL DEFAULT '',    -- owner's own words: delivery, returns... used in drafts
            installed_at TEXT NOT NULL,
            last_scan_at TEXT,
            scan_status TEXT,                        -- queued | running | done | failed
            scan_error TEXT,
            schema_checked TEXT,                     -- yes | no | unknown: Product data seen on a live product page
            UNIQUE (shop)
        );
        CREATE INDEX IF NOT EXISTS idx_shop_connections_user ON shop_connections (user_id);
        CREATE TABLE IF NOT EXISTS fixes (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            shop TEXT NOT NULL,
            kind TEXT NOT NULL,                      -- product_seo | collection_seo | collection_intro | image_alt | home_seo | product_schema
            target_id TEXT NOT NULL,                 -- Shopify GID the fix writes to
            target_label TEXT NOT NULL,              -- "Product: HEAD Evo Extreme"
            target_url TEXT,
            reason TEXT NOT NULL,                    -- why we suggest it, in plain words
            rule TEXT,                               -- matching audit rule id (CNT-02...)
            before TEXT NOT NULL,                    -- JSON of the live values when drafted
            after TEXT NOT NULL,                     -- JSON of the values we would write
            drafted_by TEXT NOT NULL DEFAULT 'rules',-- ai | rules | owner
            status TEXT NOT NULL DEFAULT 'draft',    -- draft | approved | applying | applied | failed | reverted | dismissed | stale
            error TEXT,
            created_at TEXT NOT NULL,
            approved_at TEXT,
            applied_at TEXT,
            reverted_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_fixes_user_status ON fixes (user_id, status);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_fixes_open ON fixes (shop, kind, target_id)
            WHERE status IN ('draft', 'approved', 'applying');
        CREATE TABLE IF NOT EXISTS fix_requests (
            id INTEGER PRIMARY KEY,
            user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            email TEXT NOT NULL,
            site_url TEXT NOT NULL,
            platform TEXT,
            details TEXT NOT NULL,
            budget TEXT,
            status TEXT NOT NULL DEFAULT 'new',      -- new | quoted | in_progress | done | declined
            created_at TEXT NOT NULL
        );
        """
    )


MIGRATIONS: list[Callable[[sqlite3.Connection], None]] = [
    _m1_accounts_and_billing,
    _m2_jobs,
    _m3_report_owner_ip,
    _m4_fixes,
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
