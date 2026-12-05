"""Database access for one-click fixes: connected stores, fixes and "done for you" requests."""

from __future__ import annotations

import json
from typing import Any

from app import db
from app.fixes import secrets

OPEN = ("draft", "approved", "applying")


# ---------------- connections ----------------

def save_connection(user_id: int, shop: str, tokens: dict, shop_info: dict | None = None) -> None:
    info = shop_info or {}
    with db.session() as conn:
        conn.execute(
            """INSERT INTO shop_connections (user_id, shop, access_token, access_expires_at, refresh_token, refresh_expires_at,
                                             scopes, shop_name, primary_url, currency, installed_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (shop) DO UPDATE SET user_id = excluded.user_id, access_token = excluded.access_token,
                   access_expires_at = excluded.access_expires_at, refresh_token = excluded.refresh_token,
                   refresh_expires_at = excluded.refresh_expires_at, scopes = excluded.scopes,
                   shop_name = COALESCE(excluded.shop_name, shop_name), primary_url = COALESCE(excluded.primary_url, primary_url),
                   currency = COALESCE(excluded.currency, currency)""",
            (user_id, shop, secrets.seal(tokens["access_token"]), tokens.get("access_expires_at"),
             secrets.seal(tokens.get("refresh_token")), tokens.get("refresh_expires_at"), tokens.get("scopes", ""),
             info.get("name"), (info.get("primaryDomain") or {}).get("url"), info.get("currencyCode"), db.now()),
        )


def update_tokens(shop: str, tokens: dict) -> None:
    with db.session() as conn:
        conn.execute(
            """UPDATE shop_connections SET access_token = ?, access_expires_at = ?, refresh_token = COALESCE(?, refresh_token),
                      refresh_expires_at = COALESCE(?, refresh_expires_at) WHERE shop = ?""",
            (secrets.seal(tokens["access_token"]), tokens.get("access_expires_at"), secrets.seal(tokens.get("refresh_token")),
             tokens.get("refresh_expires_at"), shop),
        )


def connection_for(user_id: int) -> dict | None:
    with db.session() as conn:
        row = conn.execute("SELECT * FROM shop_connections WHERE user_id = ? ORDER BY id DESC LIMIT 1", (user_id,)).fetchone()
    return _conn(row)


def connection_by_shop(shop: str) -> dict | None:
    with db.session() as conn:
        row = conn.execute("SELECT * FROM shop_connections WHERE shop = ?", (shop,)).fetchone()
    return _conn(row)


def _conn(row) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    d["access_token"] = secrets.unseal(d["access_token"])
    d["refresh_token"] = secrets.unseal(d.get("refresh_token"))
    return d


def set_store_facts(user_id: int, facts: str) -> None:
    with db.session() as conn:
        conn.execute("UPDATE shop_connections SET store_facts = ? WHERE user_id = ?", (facts.strip()[:600], user_id))


def set_scan(shop: str, status: str, error: str | None = None) -> None:
    with db.session() as conn:
        if status == "done":
            conn.execute("UPDATE shop_connections SET scan_status = ?, scan_error = NULL, last_scan_at = ? WHERE shop = ?",
                         (status, db.now(), shop))
        else:
            conn.execute("UPDATE shop_connections SET scan_status = ?, scan_error = ? WHERE shop = ?", (status, error, shop))


def set_schema_checked(shop: str, value: str) -> None:
    with db.session() as conn:
        conn.execute("UPDATE shop_connections SET schema_checked = ? WHERE shop = ?", (value, shop))


def forget_shop(shop: str, *, keep_history: bool = True) -> None:
    """App uninstalled (keep the fix history so the owner can see what was changed) or shop/redact
    (delete everything we hold about the shop)."""
    with db.session() as conn:
        conn.execute("DELETE FROM shop_connections WHERE shop = ?", (shop,))
        if keep_history:
            conn.execute("UPDATE fixes SET status = 'dismissed' WHERE shop = ? AND status IN ('draft', 'approved', 'applying')", (shop,))
        else:
            conn.execute("DELETE FROM fixes WHERE shop = ?", (shop,))


# ---------------- fixes ----------------

def _fix(row) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    d["before"] = json.loads(d["before"])
    d["after"] = json.loads(d["after"])
    return d


def add_fix(user_id: int, shop: str, fix: dict[str, Any]) -> int | None:
    """Store a new draft. Skipped (None) if the same target already has an open fix."""
    with db.session() as conn:
        cur = conn.execute(
            """INSERT OR IGNORE INTO fixes (user_id, shop, kind, target_id, target_label, target_url, reason, rule,
                                            before, after, drafted_by, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?)""",
            (user_id, shop, fix["kind"], fix["target_id"], fix["target_label"], fix.get("target_url"), fix["reason"],
             fix.get("rule"), json.dumps(fix["before"]), json.dumps(fix["after"]), fix.get("drafted_by", "rules"), db.now()),
        )
        return cur.lastrowid if cur.rowcount else None


def get_fix(user_id: int, fix_id: int) -> dict | None:
    with db.session() as conn:
        row = conn.execute("SELECT * FROM fixes WHERE id = ? AND user_id = ?", (fix_id, user_id)).fetchone()
    return _fix(row)


def list_fixes(user_id: int, statuses: tuple[str, ...] | None = None) -> list[dict]:
    sql, args = "SELECT * FROM fixes WHERE user_id = ?", [user_id]
    if statuses:
        sql += f" AND status IN ({','.join('?' * len(statuses))})"
        args += list(statuses)
    with db.session() as conn:
        rows = conn.execute(sql + " ORDER BY id", args).fetchall()
    return [_fix(r) for r in rows]


def open_targets(user_id: int) -> set[tuple[str, str]]:
    return {(f["kind"], f["target_id"]) for f in list_fixes(user_id, OPEN)}


def set_status(fix_id: int, status: str, *, error: str | None = None, stamp: str | None = None) -> None:
    sets, args = ["status = ?", "error = ?"], [status, error]
    if stamp:
        sets.append(f"{stamp} = ?")
        args.append(db.now())
    with db.session() as conn:
        conn.execute(f"UPDATE fixes SET {', '.join(sets)} WHERE id = ?", (*args, fix_id))


def claim_for_apply(fix_id: int) -> bool:
    """approved -> applying, atomically, so a double click or two workers can't apply one fix twice."""
    with db.session() as conn:
        cur = conn.execute("UPDATE fixes SET status = 'applying', error = NULL WHERE id = ? AND status = 'approved'", (fix_id,))
        return cur.rowcount == 1


def edit_after(user_id: int, fix_id: int, after: dict) -> bool:
    with db.session() as conn:
        cur = conn.execute(
            "UPDATE fixes SET after = ?, drafted_by = 'owner' WHERE id = ? AND user_id = ? AND status IN ('draft', 'approved')",
            (json.dumps(after), fix_id, user_id),
        )
        return cur.rowcount == 1


def update_before(fix_id: int, before: dict) -> None:
    with db.session() as conn:
        conn.execute("UPDATE fixes SET before = ? WHERE id = ?", (json.dumps(before), fix_id))


# ---------------- done-for-you requests ----------------

def add_request(user_id: int | None, email: str, site_url: str, platform: str, details: str, budget: str) -> int:
    with db.session() as conn:
        cur = conn.execute(
            "INSERT INTO fix_requests (user_id, email, site_url, platform, details, budget, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, email, site_url, platform, details, budget, db.now()),
        )
        return cur.lastrowid


def list_requests(user_id: int | None = None, limit: int = 100) -> list[dict]:
    with db.session() as conn:
        if user_id is None:
            rows = conn.execute("SELECT * FROM fix_requests ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM fix_requests WHERE user_id = ? ORDER BY id DESC LIMIT ?", (user_id, limit)).fetchall()
    return [dict(r) for r in rows]
