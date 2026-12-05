"""SQLite tables owned by the intelligence engine (same database file as app.db)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from app import db

SCHEMA = """
-- Cached DataForSEO responses, so repeat analyses don't pay twice.
CREATE TABLE IF NOT EXISTS intel_cache (
    key TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    response TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

-- Every paid API call, for the daily budget and the admin cost view.
CREATE TABLE IF NOT EXISTS intel_api_usage (
    id INTEGER PRIMARY KEY,
    provider TEXT NOT NULL,
    path TEXT NOT NULL,
    cost_usd REAL NOT NULL DEFAULT 0,
    called_at TEXT NOT NULL
);

-- Price of each tracked competitor product at each check.
CREATE TABLE IF NOT EXISTS intel_price_history (
    id INTEGER PRIMARY KEY,
    competitor_id INTEGER NOT NULL REFERENCES competitors(id) ON DELETE CASCADE,
    url TEXT NOT NULL,
    name TEXT,
    price REAL,
    compare_at REAL,
    currency TEXT,
    seen_at TEXT NOT NULL
);

-- The buyer questions each user tracks in AI answers (generated from their site, editable).
CREATE TABLE IF NOT EXISTS ai_questions (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    intent TEXT,
    source TEXT NOT NULL DEFAULT 'auto',   -- auto | user
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

-- One weekly (or on-demand) check of those questions across AI engines: the full result as JSON.
CREATE TABLE IF NOT EXISTS ai_visibility_runs (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    run_at TEXT NOT NULL,
    answers INTEGER NOT NULL DEFAULT 0,
    result TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ai_questions_user ON ai_questions (user_id, position);
CREATE INDEX IF NOT EXISTS idx_ai_runs_user ON ai_visibility_runs (user_id, run_at);
CREATE INDEX IF NOT EXISTS idx_intel_price ON intel_price_history (competitor_id, url, seen_at);
CREATE INDEX IF NOT EXISTS idx_intel_usage ON intel_api_usage (called_at);
"""

_ready: set[str] = set()


def init() -> None:
    from app import config

    if config.DATABASE_PATH in _ready:
        return
    with db.session() as conn:
        conn.executescript(SCHEMA)
    _ready.add(config.DATABASE_PATH)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------- cache ----------

def cache_get(key: str, max_age: timedelta) -> dict | None:
    init()
    with db.session() as conn:
        row = conn.execute("SELECT response, fetched_at FROM intel_cache WHERE key = ?", (key,)).fetchone()
    if not row:
        return None
    if _now() - datetime.fromisoformat(row["fetched_at"]) > max_age:
        return None
    return json.loads(row["response"])


def cache_put(key: str, path: str, response: dict) -> None:
    init()
    with db.session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO intel_cache (key, path, response, fetched_at) VALUES (?, ?, ?, ?)",
            (key, path, json.dumps(response), _now().isoformat(timespec="seconds")),
        )


def cache_delete(key: str) -> None:
    init()
    with db.session() as conn:
        conn.execute("DELETE FROM intel_cache WHERE key = ?", (key,))


# ---------- spend ----------

def record_usage(provider: str, path: str, cost: float) -> None:
    init()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO intel_api_usage (provider, path, cost_usd, called_at) VALUES (?, ?, ?, ?)",
            (provider, path, float(cost or 0), _now().isoformat(timespec="seconds")),
        )


def spend_since(hours: int = 24, provider: str = "dataforseo") -> float:
    init()
    since = (_now() - timedelta(hours=hours)).isoformat(timespec="seconds")
    with db.session() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) AS s FROM intel_api_usage WHERE provider = ? AND called_at >= ?",
            (provider, since),
        ).fetchone()
    return float(row["s"])


def spend_by_path(days: int = 30) -> list[dict]:
    init()
    since = (_now() - timedelta(days=days)).isoformat(timespec="seconds")
    with db.session() as conn:
        rows = conn.execute(
            "SELECT provider, path, COUNT(*) AS calls, SUM(cost_usd) AS cost FROM intel_api_usage "
            "WHERE called_at >= ? GROUP BY provider, path ORDER BY cost DESC",
            (since,),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------- price history ----------

def add_prices(competitor_id: int, rows: list[dict]) -> None:
    init()
    stamp = _now().isoformat(timespec="seconds")
    with db.session() as conn:
        conn.executemany(
            "INSERT INTO intel_price_history (competitor_id, url, name, price, compare_at, currency, seen_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (competitor_id, r["url"], r.get("name"), r.get("price"), r.get("compare_at"), r.get("currency"), stamp)
                for r in rows
            ],
        )


def price_history(competitor_id: int, url: str | None = None, days: int = 90) -> list[dict]:
    init()
    since = (_now() - timedelta(days=days)).isoformat(timespec="seconds")
    sql = "SELECT url, name, price, compare_at, currency, seen_at FROM intel_price_history WHERE competitor_id = ? AND seen_at >= ?"
    args: list = [competitor_id, since]
    if url:
        sql += " AND url = ?"
        args.append(url)
    with db.session() as conn:
        rows = conn.execute(sql + " ORDER BY seen_at", args).fetchall()
    return [dict(r) for r in rows]


# ---------- AI-answer tracking ----------

def ai_questions(user_id: int) -> list[dict]:
    init()
    with db.session() as conn:
        rows = conn.execute("SELECT id, text, intent, source FROM ai_questions WHERE user_id = ? ORDER BY position, id", (user_id,)).fetchall()
    return [dict(r) for r in rows]


def set_ai_questions(user_id: int, questions: list[dict]) -> None:
    """Replace a user's questions: [{"text", "intent"?, "source"?}]."""
    init()
    stamp = _now().isoformat(timespec="seconds")
    with db.session() as conn:
        conn.execute("DELETE FROM ai_questions WHERE user_id = ?", (user_id,))
        conn.executemany(
            "INSERT INTO ai_questions (user_id, text, intent, source, position, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            [(user_id, q["text"], q.get("intent"), q.get("source") or "auto", i, stamp) for i, q in enumerate(questions)],
        )


def add_ai_run(user_id: int, result: dict) -> int:
    init()
    with db.session() as conn:
        cur = conn.execute(
            "INSERT INTO ai_visibility_runs (user_id, run_at, answers, result) VALUES (?, ?, ?, ?)",
            (user_id, _now().isoformat(timespec="seconds"), int(result.get("answers_checked") or 0), json.dumps(result)),
        )
        return int(cur.lastrowid)


def ai_runs(user_id: int, limit: int = 12) -> list[dict]:
    """Newest first: [{"id", "run_at", "answers", "result"}]."""
    init()
    with db.session() as conn:
        rows = conn.execute(
            "SELECT id, run_at, answers, result FROM ai_visibility_runs WHERE user_id = ? ORDER BY run_at DESC, id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    return [{"id": r["id"], "run_at": r["run_at"], "answers": r["answers"], "result": json.loads(r["result"])} for r in rows]
