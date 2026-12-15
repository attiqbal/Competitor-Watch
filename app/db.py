"""SQLite storage. One file, no database server to run."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    store_url TEXT,
    store_name TEXT,
    digest_enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS competitors (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    url TEXT NOT NULL,
    name TEXT NOT NULL,
    last_checked TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL
);

-- Latest known state of each tracked page.
CREATE TABLE IF NOT EXISTS pages (
    id INTEGER PRIMARY KEY,
    competitor_id INTEGER NOT NULL REFERENCES competitors(id) ON DELETE CASCADE,
    url TEXT NOT NULL,
    kind TEXT NOT NULL,              -- 'home' or 'product'
    snapshot TEXT NOT NULL,          -- JSON of extracted fields
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    UNIQUE (competitor_id, url)
);

-- Every change we detect. digest_id is set once it has gone out in a digest.
CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY,
    competitor_id INTEGER NOT NULL REFERENCES competitors(id) ON DELETE CASCADE,
    page_url TEXT,
    category TEXT NOT NULL,          -- price | product | page | seo | keywords
    kind TEXT NOT NULL,              -- e.g. price_drop, new_product, title_changed
    summary TEXT NOT NULL,           -- one plain line, used without AI too
    old_value TEXT,
    new_value TEXT,
    detected_at TEXT NOT NULL,
    digest_id INTEGER REFERENCES digests(id)
);

CREATE TABLE IF NOT EXISTS keyword_snapshots (
    id INTEGER PRIMARY KEY,
    competitor_id INTEGER NOT NULL REFERENCES competitors(id) ON DELETE CASCADE,
    taken_at TEXT NOT NULL,
    data TEXT NOT NULL               -- JSON {keyword: {"rank": int, "volume": int}}
);

CREATE TABLE IF NOT EXISTS digests (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    subject TEXT NOT NULL,
    html TEXT NOT NULL,
    change_count INTEGER NOT NULL,
    emailed INTEGER NOT NULL DEFAULT 0
);

-- One-screen analysis: your site vs your competitors.
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY,
    token TEXT UNIQUE NOT NULL,      -- random id used in the report's link
    url TEXT NOT NULL,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    status TEXT NOT NULL,            -- running | done | failed
    progress TEXT,
    data TEXT,                       -- JSON result
    error TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_changes_pending ON changes (competitor_id, digest_id);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    path = Path(config.DATABASE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def session():
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init() -> None:
    from app import migrate

    with session() as conn:
        conn.executescript(SCHEMA)
    conn = connect()
    conn.isolation_level = None  # migrations manage their own transactions
    try:
        migrate.run(conn)
    finally:
        conn.close()


# ---------- users ----------

def get_or_create_user(email: str) -> sqlite3.Row:
    email = email.strip().lower()
    with session() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if row:
            return row
        conn.execute("INSERT INTO users (email, created_at) VALUES (?, ?)", (email, now()))
        return conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()


def get_user(user_id: int) -> sqlite3.Row | None:
    with session() as conn:
        return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def update_store(user_id: int, url: str, name: str) -> None:
    with session() as conn:
        conn.execute("UPDATE users SET store_url = ?, store_name = ? WHERE id = ?", (url, name, user_id))


def set_digest_enabled(user_id: int, enabled: bool) -> None:
    with session() as conn:
        conn.execute("UPDATE users SET digest_enabled = ? WHERE id = ?", (1 if enabled else 0, user_id))


def all_users() -> list[sqlite3.Row]:
    with session() as conn:
        return conn.execute("SELECT * FROM users ORDER BY id").fetchall()


# ---------- competitors ----------

def add_competitor(user_id: int, url: str, name: str) -> int:
    with session() as conn:
        cur = conn.execute(
            "INSERT INTO competitors (user_id, url, name, created_at) VALUES (?, ?, ?, ?)",
            (user_id, url, name, now()),
        )
        return cur.lastrowid


def list_competitors(user_id: int | None = None) -> list[sqlite3.Row]:
    with session() as conn:
        if user_id is None:
            return conn.execute("SELECT * FROM competitors ORDER BY id").fetchall()
        return conn.execute(
            "SELECT * FROM competitors WHERE user_id = ? ORDER BY id", (user_id,)
        ).fetchall()


def get_competitor(competitor_id: int) -> sqlite3.Row | None:
    with session() as conn:
        return conn.execute("SELECT * FROM competitors WHERE id = ?", (competitor_id,)).fetchone()


def delete_competitor(user_id: int, competitor_id: int) -> None:
    with session() as conn:
        conn.execute("DELETE FROM competitors WHERE id = ? AND user_id = ?", (competitor_id, user_id))


def mark_checked(competitor_id: int, error: str | None) -> None:
    with session() as conn:
        conn.execute(
            "UPDATE competitors SET last_checked = ?, last_error = ? WHERE id = ?",
            (now(), error, competitor_id),
        )


# ---------- pages ----------

def get_pages(competitor_id: int) -> dict[str, dict]:
    with session() as conn:
        rows = conn.execute("SELECT * FROM pages WHERE competitor_id = ?", (competitor_id,)).fetchall()
    return {r["url"]: {"kind": r["kind"], "snapshot": json.loads(r["snapshot"])} for r in rows}


def save_page(competitor_id: int, url: str, kind: str, snapshot: dict) -> None:
    ts = now()
    with session() as conn:
        conn.execute(
            """INSERT INTO pages (competitor_id, url, kind, snapshot, first_seen, last_seen)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT (competitor_id, url)
               DO UPDATE SET snapshot = excluded.snapshot, kind = excluded.kind, last_seen = excluded.last_seen""",
            (competitor_id, url, kind, json.dumps(snapshot, sort_keys=True), ts, ts),
        )


def delete_page(competitor_id: int, url: str) -> None:
    with session() as conn:
        conn.execute("DELETE FROM pages WHERE competitor_id = ? AND url = ?", (competitor_id, url))


def count_pages(competitor_id: int) -> int:
    with session() as conn:
        return conn.execute("SELECT COUNT(*) FROM pages WHERE competitor_id = ?", (competitor_id,)).fetchone()[0]


# ---------- changes ----------

def add_changes(competitor_id: int, changes: list[dict]) -> None:
    if not changes:
        return
    ts = now()
    with session() as conn:
        conn.executemany(
            """INSERT INTO changes (competitor_id, page_url, category, kind, summary, old_value, new_value, detected_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    competitor_id,
                    c.get("page_url"),
                    c["category"],
                    c["kind"],
                    c["summary"],
                    None if c.get("old") is None else str(c["old"]),
                    None if c.get("new") is None else str(c["new"]),
                    ts,
                )
                for c in changes
            ],
        )


def pending_changes(user_id: int) -> list[sqlite3.Row]:
    with session() as conn:
        return conn.execute(
            """SELECT ch.*, co.name AS competitor_name, co.url AS competitor_url
               FROM changes ch JOIN competitors co ON co.id = ch.competitor_id
               WHERE co.user_id = ? AND ch.digest_id IS NULL
               ORDER BY co.name, ch.category, ch.id""",
            (user_id,),
        ).fetchall()


def recent_changes(user_id: int, limit: int = 50) -> list[sqlite3.Row]:
    with session() as conn:
        return conn.execute(
            """SELECT ch.*, co.name AS competitor_name
               FROM changes ch JOIN competitors co ON co.id = ch.competitor_id
               WHERE co.user_id = ? ORDER BY ch.id DESC LIMIT ?""",
            (user_id, limit),
        ).fetchall()


# ---------- keywords ----------

def latest_keywords(competitor_id: int) -> dict | None:
    with session() as conn:
        row = conn.execute(
            "SELECT data FROM keyword_snapshots WHERE competitor_id = ? ORDER BY id DESC LIMIT 1",
            (competitor_id,),
        ).fetchone()
    return json.loads(row["data"]) if row else None


def save_keywords(competitor_id: int, data: dict) -> None:
    with session() as conn:
        conn.execute(
            "INSERT INTO keyword_snapshots (competitor_id, taken_at, data) VALUES (?, ?, ?)",
            (competitor_id, now(), json.dumps(data)),
        )


# ---------- digests ----------

def save_digest(user_id: int, subject: str, html: str, change_ids: list[int], emailed: bool) -> int:
    with session() as conn:
        cur = conn.execute(
            "INSERT INTO digests (user_id, created_at, subject, html, change_count, emailed) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, now(), subject, html, len(change_ids), 1 if emailed else 0),
        )
        digest_id = cur.lastrowid
        conn.executemany("UPDATE changes SET digest_id = ? WHERE id = ?", [(digest_id, i) for i in change_ids])
        return digest_id


def list_digests(user_id: int) -> list[sqlite3.Row]:
    with session() as conn:
        return conn.execute(
            "SELECT id, created_at, subject, change_count, emailed FROM digests WHERE user_id = ? ORDER BY id DESC",
            (user_id,),
        ).fetchall()


def get_digest(user_id: int, digest_id: int) -> sqlite3.Row | None:
    with session() as conn:
        return conn.execute(
            "SELECT * FROM digests WHERE id = ? AND user_id = ?", (digest_id, user_id)
        ).fetchone()


# ---------- reports ----------

def create_report(token: str, url: str, user_id: int | None = None) -> None:
    with session() as conn:
        conn.execute(
            "INSERT INTO reports (token, url, user_id, status, progress, created_at) VALUES (?, ?, ?, 'running', 'Starting', ?)",
            (token, url, user_id, now()),
        )


def update_report(token: str, **fields) -> None:
    if "data" in fields and not isinstance(fields["data"], str):
        fields["data"] = json.dumps(fields["data"])
    cols = ", ".join(f"{k} = ?" for k in fields)
    with session() as conn:
        conn.execute(f"UPDATE reports SET {cols} WHERE token = ?", (*fields.values(), token))


def get_report(token: str) -> dict | None:
    with session() as conn:
        row = conn.execute("SELECT * FROM reports WHERE token = ?", (token,)).fetchone()
    if not row:
        return None
    out = dict(row)
    out["data"] = json.loads(row["data"]) if row["data"] else None
    return out


def claim_report(token: str, user_id: int) -> None:
    with session() as conn:
        conn.execute("UPDATE reports SET user_id = ? WHERE token = ? AND user_id IS NULL", (user_id, token))


def list_reports(user_id: int) -> list[sqlite3.Row]:
    with session() as conn:
        return conn.execute(
            "SELECT token, url, status, created_at FROM reports WHERE user_id = ? ORDER BY id DESC", (user_id,)
        ).fetchall()


def recent_report_count(minutes: int = 60) -> int:
    with session() as conn:
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="seconds")
        return conn.execute("SELECT COUNT(*) FROM reports WHERE created_at >= ?", (cutoff,)).fetchone()[0]


def prune_anonymous_reports(days: int) -> int:
    """Delete reports made without signing in once they are `days` old (privacy policy promise)."""
    if days <= 0:
        return 0
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    with session() as conn:
        return conn.execute("DELETE FROM reports WHERE user_id IS NULL AND created_at < ?", (cutoff,)).rowcount
