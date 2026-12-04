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
