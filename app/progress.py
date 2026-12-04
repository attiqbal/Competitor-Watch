"""Before-and-after tracking: prove the fixes worked.

1. Baseline. When a signed-in owner gets a report on their own site, we save its scores (SEO health,
   AI-search readiness, estimated traffic) and choose the searches to track (their biggest rankings plus
   the competitor gaps the advice targets, capped by plan.rank_keywords).
2. Fixes. Ticking "I've done this" on a report saves the fix with the date.
3. Re-checks. Each week (the night before the digest) we re-run the audit on the owner's site and check
   every tracked search on Google itself (DataForSEO SERP API, standard queue). DataForSEO's Labs rankings
   refresh only every few weeks, so they are used for the first baseline only, and marked as such.
4. Results. For each fix: the scores and positions just before it was ticked against the latest re-check,
   and whether the audit rule behind it now passes. Shown on the dashboard and in the weekly email
   ("Since you fixed X on 3 Dec, you moved from 23rd to 9th for 'oud candles'").

Honesty rules: we say "since", never "because"; positions move for many reasons. Numbers come only from
our own stored checks. A search we didn't find in the results we read is "not in the top 30", not a rank.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone

from app import crawler, db, plans, tasks
from app.intel import dataforseo

log = logging.getLogger(__name__)

PENDING_GIVE_UP = timedelta(hours=6)    # a queued Google check that never came back
MANUAL_RECHECK_EVERY = timedelta(hours=20)
CAVEAT = ("Positions move for many reasons (Google updates, competitors, seasons), so this shows what changed "
          "after each fix, not proof that the fix caused it.")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ts(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat(timespec="seconds")


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def rank_text(rank: int | None, depth: int | None = None) -> str:
    return ordinal(rank) if rank else f"not in the top {depth or dataforseo.RANK_DEPTH}"


def short_date(stamp: str | None) -> str:
    if not stamp:
        return ""
    d = datetime.fromisoformat(stamp)
    return f"{d.day} {d.strftime('%b')}"


# ---------- baseline from a report ----------

def failing_rules(seo_audit: dict | None) -> list[str]:
    """Audit rule ids with a critical or warning finding (tips don't count)."""
    if not seo_audit:
        return []
    found = list(seo_audit.get("findings") or []) + list((seo_audit.get("aeo") or {}).get("findings") or [])
    return sorted({f["rule"] for f in found if f.get("rule") and f.get("severity") in ("critical", "warning")})


def _same_site(user, domain: str) -> bool:
    return bool(user and user["store_url"]) and crawler.domain_of(user["store_url"]) == domain


def record_report(user_id: int, token: str, data: dict | None) -> bool:
    """Save a finished report on the owner's own site as a snapshot (the first one is the baseline),
    choose searches to track, and queue a Google check of them. Returns True if a snapshot was saved."""
    user = db.get_user(user_id)
    if not data or not _same_site(user, data.get("domain") or ""):
        return False
    you = data.get("you") or {}
    audit = you.get("seo_audit")
    with db.session() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO site_snapshots (user_id, domain, taken_at, source, report_token, seo_score, aeo_score, "
            "traffic, keywords, failing) VALUES (?, ?, ?, 'report', ?, ?, ?, ?, ?, ?)",
            (user_id, data["domain"], _ts(), token, you.get("seo_score"), you.get("aeo_score"),
             you.get("traffic"), you.get("keywords"), json.dumps(failing_rules(audit))),
        )
        saved = cur.rowcount > 0
    if saved:
        seed_keywords(user_id, data)
        queue_rank_check(user_id)
    return saved


def seed_keywords(user_id: int, data: dict) -> list[str]:
    """Pick searches to track if the owner has none yet: mostly the ones they already rank for
    (biggest first), plus the competitor gaps a fix might win. Records the report's Labs positions as
    the starting point, marked 'labs' (DataForSEO's database, refreshed every few weeks)."""
    if tracked(user_id):
        return []
    cap = plans.for_user(db.get_user(user_id)).rank_keywords
    if cap <= 0:
        return []
    brand = {w.lower() for w in (data.get("niche") or {}).get("brand_words") or []}

    def ok(kw: str) -> bool:
        words = set(kw.lower().split())
        return bool(kw) and not (words & brand)

    ranks = (data.get("you") or {}).get("ranks") or {}
    ranking = sorted(((k, v) for k, v in ranks.items() if ok(k)), key=lambda kv: -((kv[1] or {}).get("volume") or 0))
    gaps = [g for g in data.get("keyword_gaps") or [] if ok(g.get("keyword") or "")]
    n_gaps = min(len(gaps), cap // 3 or (1 if cap > 1 else 0))
    chosen: list[tuple[str, int | None, str]] = [(k, (v or {}).get("volume"), "ranking") for k, v in ranking[: cap - n_gaps]]
    chosen += [(g["keyword"], g.get("volume"), "gap") for g in gaps[:n_gaps]]
    for k, v in ranking[cap - n_gaps:]:  # fill up if there were fewer gaps
        if len(chosen) >= cap:
            break
        chosen.append((k, (v or {}).get("volume"), "ranking"))
    chosen = chosen[:cap]
    stamp = _ts()
    with db.session() as conn:
        for kw, vol, src in chosen:
            conn.execute(
                "INSERT OR IGNORE INTO tracked_keywords (user_id, keyword, volume, source, added_at) VALUES (?, ?, ?, ?, ?)",
                (user_id, kw, vol, src, stamp),
            )
            if ranks:  # a search missing from your rankings (e.g. a gap) is "not in the top 30"
                rank = (ranks.get(kw) or {}).get("rank")
                conn.execute(
                    "INSERT INTO rank_checks (user_id, keyword, source, status, rank, url, depth, posted_at, checked_at) "
                    "VALUES (?, ?, 'labs', 'done', ?, ?, 30, ?, ?)",
                    (user_id, kw, rank, (ranks.get(kw) or {}).get("url"), stamp, stamp),
                )
    return [c[0] for c in chosen]


# ---------- tracked searches ----------

def tracked(user_id: int) -> list[dict]:
    with db.session() as conn:
        rows = conn.execute("SELECT * FROM tracked_keywords WHERE user_id = ? ORDER BY COALESCE(volume, 0) DESC, id",
                            (user_id,)).fetchall()
    return [dict(r) for r in rows]


def add_keyword(user_id: int, keyword: str) -> str | None:
    """Track one more search. Returns an error message, or None when added."""
    kw = " ".join((keyword or "").lower().split())[:120]
    if len(kw) < 2:
        return "Type the search people use, e.g. \"soy candles uk\"."
    cap = plans.for_user(db.get_user(user_id)).rank_keywords
    current = tracked(user_id)
    if any(t["keyword"] == kw for t in current):
        return f"\"{kw}\" is already tracked."
    if len(current) >= cap:
        return f"Your plan tracks up to {cap} searches. Remove one, or upgrade to track more."
    with db.session() as conn:
        conn.execute("INSERT INTO tracked_keywords (user_id, keyword, source, added_at) VALUES (?, ?, 'manual', ?)",
                     (user_id, kw, _ts()))
    return None


def remove_keyword(user_id: int, keyword_id: int) -> None:
    with db.session() as conn:
        conn.execute("DELETE FROM tracked_keywords WHERE id = ? AND user_id = ?", (keyword_id, user_id))


# ---------- Google position checks ----------

def queue_rank_check(user_id: int, priority: int = 0) -> int | None:
    if not dataforseo.enabled():
        return None
    return tasks.enqueue("rank_check", {"user_id": user_id}, dedupe_key=f"ranks:{user_id}", priority=priority)


def last_live_check(user_id: int) -> str | None:
    with db.session() as conn:
        row = conn.execute("SELECT MAX(posted_at) FROM rank_checks WHERE user_id = ? AND source = 'serp'", (user_id,)).fetchone()
    return row[0]


def can_recheck_now(user_id: int) -> bool:
    last = last_live_check(user_id)
    return not last or _now() - datetime.fromisoformat(last) >= MANUAL_RECHECK_EVERY


def run_rank_check(user_id: int) -> int:
    """Queue a Google check of every tracked search (within the plan's cap). Returns how many were queued."""
    user = db.get_user(user_id)
    if user is None or not user["store_url"] or not dataforseo.enabled():
        return 0
    cap = plans.for_user(user).rank_keywords
    domain = crawler.domain_of(user["store_url"])
    with db.session() as conn:
        waiting = {r[0] for r in conn.execute(
            "SELECT keyword FROM rank_checks WHERE user_id = ? AND status = 'pending'", (user_id,))}
    keywords = [t["keyword"] for t in tracked(user_id)[:cap] if t["keyword"] not in waiting]
    if not keywords:
        return 0
    posted = dataforseo.post_rank_checks(keywords)
    stamp = _ts()
    with db.session() as conn:
        for p in posted:
            if "items" in p:  # demo mode answers at once
                rank, url = dataforseo.find_rank(p["items"], domain)
                conn.execute(
                    "INSERT INTO rank_checks (user_id, keyword, source, task_id, status, rank, url, depth, posted_at, checked_at) "
                    "VALUES (?, ?, 'serp', ?, 'done', ?, ?, ?, ?, ?)",
                    (user_id, p["keyword"], p["task_id"], rank, url, dataforseo.RANK_DEPTH, stamp, stamp),
                )
            else:
                conn.execute(
                    "INSERT INTO rank_checks (user_id, keyword, source, task_id, status, depth, posted_at) "
                    "VALUES (?, ?, 'serp', ?, 'pending', ?, ?)",
                    (user_id, p["keyword"], p["task_id"], dataforseo.RANK_DEPTH, stamp),
                )
    if any("items" not in p for p in posted):
        tasks.enqueue("rank_collect", {"user_id": user_id}, delay_seconds=300, max_attempts=6,
                      dedupe_key=f"rank_collect:{user_id}")
    return len(posted)


def collect_ranks(user_id: int) -> int:
    """Pick up finished Google checks. Raises while some are still queued, so the job retries later
    (after 1, 4, 16, 64 minutes...). Checks that never come back are marked failed after 6 hours."""
    user = db.get_user(user_id)
    if user is None or not user["store_url"]:
        return 0
    domain = crawler.domain_of(user["store_url"])
    with db.session() as conn:
        pending = [dict(r) for r in conn.execute(
            "SELECT * FROM rank_checks WHERE user_id = ? AND status = 'pending'", (user_id,))]
    done = 0
    still = 0
    for row in pending:
        try:
            items = dataforseo.get_rank_check(row["task_id"])
        except Exception as exc:  # noqa: BLE001
            log.info("Rank check %s failed: %s", row["task_id"], exc)
            items = None
        with db.session() as conn:
            if items is not None:
                rank, url = dataforseo.find_rank(items, domain)
                conn.execute("UPDATE rank_checks SET status = 'done', rank = ?, url = ?, checked_at = ? WHERE id = ?",
                             (rank, url, _ts(), row["id"]))
                done += 1
            elif _now() - datetime.fromisoformat(row["posted_at"]) > PENDING_GIVE_UP:
                conn.execute("UPDATE rank_checks SET status = 'failed', checked_at = ? WHERE id = ?", (_ts(), row["id"]))
            else:
                still += 1
    if still:
        raise RuntimeError(f"{still} Google checks still queued at DataForSEO; will look again")
    return done


# ---------- the weekly re-check of your own site ----------

def recheck_due(user, today: datetime | None = None) -> bool:
    """Weekly plans re-check every week; Free once a month (with its monthly digest)."""
    if not user["store_url"]:
        return False
    if plans.for_user(user).digest == "weekly":
        return True
    return (today or _now()).day <= 7


def recheck_site(user_id: int) -> int | None:
    """Re-run the audit on the owner's site, refresh the traffic estimate, save a snapshot and queue the
    Google checks. Uses the same audit settings as the report, so scores are comparable."""
    import os

    user = db.get_user(user_id)
    if user is None or not user["store_url"]:
        return None
    domain = crawler.domain_of(user["store_url"])
    seo = aeo = traffic = keywords = None
    failing: list[str] = []
    try:
        from app.seo import audit as seo_audit

        res = seo_audit.audit_site(user["store_url"], with_vitals=bool(os.environ.get("PAGESPEED_API_KEY")),
                                   check_links=True, check_bots=True)
        if any(200 <= (p.get("status") or 0) < 300 for p in res.get("pages") or []):
            seo = int(res["score"])
            aeo = (res.get("aeo") or {}).get("score")
            failing = failing_rules({"findings": res.get("findings"), "aeo": res.get("aeo")})
    except Exception as exc:  # noqa: BLE001
        log.info("Weekly audit failed for %s: %s", domain, exc)
    if dataforseo.enabled():
        try:
            est = dataforseo.traffic_estimates([domain]).get(domain) or {}
            traffic, keywords = est.get("traffic"), est.get("keywords")
        except Exception as exc:  # noqa: BLE001
            log.info("Traffic estimate failed for %s: %s", domain, exc)
    snap_id = None
    if seo is not None or traffic is not None:
        with db.session() as conn:
            snap_id = conn.execute(
                "INSERT INTO site_snapshots (user_id, domain, taken_at, source, seo_score, aeo_score, traffic, keywords, failing) "
                "VALUES (?, ?, ?, 'weekly', ?, ?, ?, ?, ?)",
                (user_id, domain, _ts(), seo, aeo, traffic, keywords, json.dumps(failing)),
            ).lastrowid
    try:
        run_rank_check(user_id)
    except dataforseo.BudgetExceeded as exc:
        log.info("Rank check skipped for %s: %s", domain, exc)
    return snap_id


# ---------- fixes ----------

def mark_fix(user_id: int, token: str, fix_key: str, fix: dict | None, done: bool) -> None:
    with db.session() as conn:
        if not done:
            conn.execute("DELETE FROM applied_fixes WHERE user_id = ? AND report_token = ? AND fix_key = ?",
                         (user_id, token, fix_key))
            return
        if not fix:
            return
        detail = " ".join(str(fix.get(k) or "") for k in ("why", "how"))[:4000]
        conn.execute(
            "INSERT OR IGNORE INTO applied_fixes (user_id, report_token, fix_key, title, rule_id, detail, applied_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, token, fix_key, (fix.get("title") or "A fix")[:300], fix.get("rule"), detail, _ts()),
        )


def applied_keys(user_id: int, token: str) -> set[str]:
    with db.session() as conn:
        return {r[0] for r in conn.execute(
            "SELECT fix_key FROM applied_fixes WHERE user_id = ? AND report_token = ?", (user_id, token))}


# ---------- reading it back ----------

def _snapshots(user_id: int) -> list[dict]:
    with db.session() as conn:
        rows = conn.execute("SELECT * FROM site_snapshots WHERE user_id = ? ORDER BY taken_at, id", (user_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["failing"] = json.loads(d["failing"] or "[]")
        out.append(d)
    return out


def _rank_history(user_id: int) -> dict[str, list[dict]]:
    with db.session() as conn:
        rows = conn.execute(
            "SELECT keyword, source, rank, url, depth, checked_at FROM rank_checks "
            "WHERE user_id = ? AND status = 'done' ORDER BY checked_at, id", (user_id,)).fetchall()
    hist: dict[str, list[dict]] = {}
    for r in rows:
        hist.setdefault(r["keyword"], []).append(dict(r))
    return hist


def _fixes(user_id: int) -> list[dict]:
    with db.session() as conn:
        rows = conn.execute("SELECT * FROM applied_fixes WHERE user_id = ? ORDER BY applied_at, id", (user_id,)).fetchall()
    return [dict(r) for r in rows]


def _at_or_before(rows: list[dict], stamp: str, key: str) -> dict | None:
    before = [r for r in rows if (r.get(key) or "") <= stamp]
    return before[-1] if before else None


def _after(rows: list[dict], stamp: str, key: str) -> dict | None:
    after = [r for r in rows if (r.get(key) or "") > stamp]
    return after[-1] if after else None


def _move(before: dict | None, after: dict | None) -> dict | None:
    """A position change between two checks. `gain` > 0 means you moved up."""
    if not before or not after:
        return None
    b, a = before["rank"], after["rank"]
    depth = after.get("depth") or dataforseo.RANK_DEPTH
    if b is None and a is None:
        return None
    gain = (depth + 1 if b is None else b) - (depth + 1 if a is None else a)
    return {"before": b, "after": a, "gain": gain, "depth": depth,
            "text": f"from {rank_text(b, before.get('depth'))} to {rank_text(a, depth)}",
            "before_source": before["source"], "after_at": after["checked_at"]}


def _linked_keywords(fix: dict, keywords: list[str]) -> list[str]:
    """Tracked searches a fix talks about, e.g. a fix titled 'Add a page for "oud candles"'."""
    text = " ".join([fix.get("title") or "", fix.get("detail") or ""]).lower()
    text = re.sub(r"\s+", " ", text)
    return [k for k in keywords if re.search(r"(?<![a-z0-9])" + re.escape(k.lower()) + r"(?![a-z0-9])", text)]


def _delta(a, b) -> dict | None:
    if a is None or b is None:
        return None
    return {"before": a, "after": b, "change": b - a}


def fix_outcome(fix: dict, snaps: list[dict], hist: dict[str, list[dict]]) -> dict:
    at = fix["applied_at"]
    before = _at_or_before(snaps, at, "taken_at") or (snaps[0] if snaps else None)
    after = _after(snaps, at, "taken_at")
    out = {"fix": fix, "date": short_date(at), "waiting": after is None, "verified": None,
           "seo": None, "aeo": None, "moves": [], "linked": False}
    if after:
        out["seo"] = _delta(before and before["seo_score"], after["seo_score"])
        out["aeo"] = _delta(before and before["aeo_score"], after["aeo_score"])
        if fix.get("rule_id") and after["seo_score"] is not None:
            out["verified"] = fix["rule_id"] not in after["failing"]
    linked = _linked_keywords(fix, list(hist))
    out["linked"] = bool(linked)
    for kw in linked or list(hist):
        rows = hist[kw]
        mv = _move(_at_or_before(rows, at, "checked_at"), _after(rows, at, "checked_at"))
        if mv and (linked or mv["gain"]):
            out["moves"].append({"keyword": kw, **mv})
    out["moves"].sort(key=lambda m: -abs(m["gain"]))
    if not linked:
        out["moves"] = [m for m in out["moves"] if m["gain"] > 0][:2]
    return out


def fix_sentence(o: dict) -> str:
    """'Since you fixed “X” on 3 Dec, you moved from 23rd to 9th for "oud candles"; SEO health 62 → 78.'"""
    title = o["fix"]["title"]
    head = f"Since you fixed “{title}” on {o['date']}"
    if o["waiting"] and not o["moves"]:
        return f"{head}: we'll show the effect after the next weekly re-check."
    bits = []
    for m in o["moves"][:2]:
        if m["gain"] > 0:
            bits.append(f'you moved {m["text"]} for "{m["keyword"]}"')
        elif m["gain"] < 0:
            bits.append(f'you slipped {m["text"]} for "{m["keyword"]}"')
        else:
            bits.append(f'you\'re still {rank_text(m["after"], m["depth"])} for "{m["keyword"]}"')
    if o["seo"] and o["seo"]["change"]:
        bits.append(f'SEO health {o["seo"]["before"]} → {o["seo"]["after"]}')
    if o["aeo"] and o["aeo"]["change"]:
        bits.append(f'AI-search readiness {o["aeo"]["before"]} → {o["aeo"]["after"]}')
    text = head + (", " + "; ".join(bits) if bits else ": no change in your scores or tracked searches yet")
    if o["verified"] is True:
        text += ". Our re-check confirms the problem is gone"
    elif o["verified"] is False:
        text += ". Our last re-check still finds this problem on your site"
    return text + "."


def summary(user_id: int) -> dict:
    """Everything the dashboard's results card and the digest need."""
    snaps = _snapshots(user_id)
    hist = _rank_history(user_id)
    keywords = tracked(user_id)
    fixes = _fixes(user_id)
    with db.session() as conn:
        pending = conn.execute("SELECT COUNT(*) FROM rank_checks WHERE user_id = ? AND status = 'pending'", (user_id,)).fetchone()[0]

    base, now = (snaps[0], snaps[-1]) if snaps else (None, None)
    kw_rows = []
    for t in keywords:
        rows = hist.get(t["keyword"]) or []
        first, last = (rows[0], rows[-1]) if rows else (None, None)
        mv = _move(first, last) if first is not last else None
        kw_rows.append({
            **t, "first": first, "last": last, "move": mv,
            "first_text": rank_text(first["rank"], first["depth"]) if first else "–",
            "last_text": rank_text(last["rank"], last["depth"]) if last else "Waiting for first check",
            "spark": [r["rank"] for r in rows if r["source"] == "serp"][-8:],
            "depth": (last or {}).get("depth") or dataforseo.RANK_DEPTH,
        })

    def top10(pick) -> int | None:
        vals = [pick(k) for k in kw_rows if pick(k)]
        return sum(1 for r in vals if r["rank"] and r["rank"] <= 10) if vals else None

    outcomes = [fix_outcome(f, snaps, hist) for f in reversed(fixes)]
    for o in outcomes:
        o["sentence"] = fix_sentence(o)

    events = []
    for prev, s in zip([None] + snaps[:-1], snaps):
        label = "Baseline from your report" if prev is None else ("Report" if s["source"] == "report" else "Weekly re-check")
        parts = []
        for key, name in (("seo_score", "SEO health"), ("aeo_score", "AI-search readiness")):
            if s[key] is not None:
                d = s[key] - prev[key] if prev and prev[key] is not None else None
                parts.append(f"{name} {s[key]}" + (f" ({d:+d})" if d else ""))
        events.append({"at": s["taken_at"], "kind": "check", "title": label, "text": ", ".join(parts)})
    for f in fixes:
        events.append({"at": f["applied_at"], "kind": "fix", "title": "You fixed", "text": f["title"]})
    for kw, rows in hist.items():
        for prev, r in zip(rows, rows[1:]):
            mv = _move(prev, r)
            if mv and r["source"] == "serp" and (abs(mv["gain"]) >= 3 or ((mv["after"] or 99) <= 10 < (mv["before"] or 99))):
                events.append({"at": r["checked_at"], "kind": "up" if mv["gain"] > 0 else "down",
                               "title": "Moved up" if mv["gain"] > 0 else "Moved down",
                               "text": f'"{kw}" {mv["text"]}'})
    events.sort(key=lambda e: e["at"], reverse=True)
    for e in events:
        e["date"] = short_date(e["at"])

    return {
        "has_data": bool(snaps or kw_rows),
        "baseline_at": short_date(base["taken_at"]) if base else None,
        "latest_at": short_date(now["taken_at"]) if now else None,
        "seo": _delta(base and base["seo_score"], now and now["seo_score"]) if base is not now else None,
        "aeo": _delta(base and base["aeo_score"], now and now["aeo_score"]) if base is not now else None,
        "traffic": _delta(base and base["traffic"], now and now["traffic"]) if base is not now else None,
        "seo_now": now and now["seo_score"], "aeo_now": now and now["aeo_score"], "traffic_now": now and now["traffic"],
        "top10": {"before": top10(lambda k: k["first"]), "after": top10(lambda k: k["last"])},
        "keywords": kw_rows,
        "outcomes": outcomes,
        "events": events[:30],
        "pending_checks": pending,
        "last_live_check": short_date(last_live_check(user_id)),
        "caveat": CAVEAT,
    }


def digest_section(user_id: int, days: int = 120) -> dict | None:
    """'Your results' lines for the weekly email: one per recent fix with something to report, plus the
    overall change since the baseline. None when there's nothing to say yet."""
    s = summary(user_id)
    if not s["has_data"]:
        return None
    cutoff = _ts(_now() - timedelta(days=days))
    lines = [o["sentence"] for o in s["outcomes"] if o["fix"]["applied_at"] >= cutoff][:4]
    overall = []
    if s["seo"] and s["seo"]["change"]:
        overall.append(f'SEO health {s["seo"]["before"]} → {s["seo"]["after"]}')
    if s["aeo"] and s["aeo"]["change"]:
        overall.append(f'AI-search readiness {s["aeo"]["before"]} → {s["aeo"]["after"]}')
    t = s["top10"]
    if t["before"] is not None and t["after"] is not None and t["before"] != t["after"]:
        overall.append(f'tracked searches on Google\'s first page {t["before"]} → {t["after"]}')
    ups = sorted((k for k in s["keywords"] if k["move"] and k["move"]["gain"] > 0), key=lambda k: -k["move"]["gain"])
    if ups:
        overall.append(f'best mover "{ups[0]["keyword"]}" {ups[0]["move"]["text"]}')
    since = f'Since your baseline on {s["baseline_at"]}: ' + "; ".join(overall) + "." if overall and s["baseline_at"] else None
    if not lines and not since:
        return None
    return {"lines": lines, "since": since, "caveat": CAVEAT}
