"""Database access for measurement: Search Console / Bing connections and saved snapshots."""

from __future__ import annotations

import json

from app import db
from app.fixes import secrets


def _row(r) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    d["secret"] = secrets.unseal(d.get("secret"))
    d["access_token"] = secrets.unseal(d.get("access_token"))
    d["sites"] = json.loads(d.get("sites") or "[]")
    return d


def connection(user_id: int, provider: str) -> dict | None:
    with db.session() as conn:
        return _row(conn.execute("SELECT * FROM measure_connections WHERE user_id = ? AND provider = ?",
                                 (user_id, provider)).fetchone())


def save_connection(user_id: int, provider: str, *, site: str | None, secret: str | None, access_token: str | None = None,
                    access_expires_at: str | None = None, sites: list[str] | None = None) -> None:
    with db.session() as conn:
        conn.execute(
            """INSERT INTO measure_connections (user_id, provider, site, secret, access_token, access_expires_at, sites, connected_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (user_id, provider) DO UPDATE SET site = excluded.site,
                   secret = COALESCE(excluded.secret, secret), access_token = excluded.access_token,
                   access_expires_at = excluded.access_expires_at, sites = excluded.sites,
                   connected_at = excluded.connected_at, last_error = NULL""",
            (user_id, provider, site, secrets.seal(secret), secrets.seal(access_token), access_expires_at,
             json.dumps(sites or []), db.now()),
        )


def update_access(user_id: int, provider: str, access_token: str, expires_at: str) -> None:
    with db.session() as conn:
        conn.execute("UPDATE measure_connections SET access_token = ?, access_expires_at = ? WHERE user_id = ? AND provider = ?",
                     (secrets.seal(access_token), expires_at, user_id, provider))


def set_site(user_id: int, provider: str, site: str) -> None:
    with db.session() as conn:
        conn.execute("UPDATE measure_connections SET site = ? WHERE user_id = ? AND provider = ?", (site, user_id, provider))


def set_error(user_id: int, provider: str, error: str | None) -> None:
    with db.session() as conn:
        conn.execute("UPDATE measure_connections SET last_error = ? WHERE user_id = ? AND provider = ?",
                     ((error or "")[:300] or None, user_id, provider))


def forget(user_id: int, provider: str) -> None:
    with db.session() as conn:
        conn.execute("DELETE FROM measure_connections WHERE user_id = ? AND provider = ?", (user_id, provider))


def users_with_connections() -> list[int]:
    with db.session() as conn:
        return [r[0] for r in conn.execute("SELECT DISTINCT user_id FROM measure_connections").fetchall()]


# ---------------- snapshots ----------------

def add_snapshot(user_id: int, kind: str, data: dict) -> int:
    with db.session() as conn:
        cur = conn.execute("INSERT INTO measure_snapshots (user_id, kind, taken_at, data) VALUES (?, ?, ?, ?)",
                           (user_id, kind, db.now(), json.dumps(data)))
        return int(cur.lastrowid)


def snapshots(user_id: int, kind: str, limit: int = 12) -> list[dict]:
    """Newest first."""
    with db.session() as conn:
        rows = conn.execute("SELECT taken_at, data FROM measure_snapshots WHERE user_id = ? AND kind = ? "
                            "ORDER BY taken_at DESC, id DESC LIMIT ?", (user_id, kind, limit)).fetchall()
    return [{"taken_at": r["taken_at"], "data": json.loads(r["data"])} for r in rows]


def latest(user_id: int, kind: str) -> dict | None:
    rows = snapshots(user_id, kind, limit=1)
    return rows[0] if rows else None


def prune(keep: int = 52) -> None:
    """Keep the newest `keep` snapshots per user and kind (a year of weekly runs)."""
    with db.session() as conn:
        conn.execute("""DELETE FROM measure_snapshots WHERE id IN (
            SELECT id FROM (SELECT id, ROW_NUMBER() OVER (PARTITION BY user_id, kind ORDER BY taken_at DESC, id DESC) AS n
                            FROM measure_snapshots) WHERE n > ?)""", (keep,))
