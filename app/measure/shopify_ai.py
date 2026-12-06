"""AI-referred visits and sales for a connected Shopify store.

Visits: ShopifyQL `FROM sessions` grouped by referrer (needs the read_reports scope). Bot sessions are left out
(human_or_bot_session = 'human'). The query shape was run against a real store (teamsupply.uk, 2026-12-06).
Sales: the Admin API `orders` connection with each order's customerJourneySummary (needs read_orders, which
reaches the last 60 days; enough for 28 days plus the 28 before). An order counts as AI-referred when the
first or the last recorded visit came from an AI assistant. Shopify only fills the journey when its
analytics saw the visit, so orders without one are counted as "source unknown", never as AI.

Docs: https://shopify.dev/docs/api/shopifyql (sessions schema), https://shopify.dev/docs/api/admin-graphql (Order,
CustomerJourneySummary, CustomerVisit).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.measure import referrers

log = logging.getLogger(__name__)

PERIOD_DAYS = 28
NEEDED_SCOPES = ("read_reports", "read_orders")

SESSIONS_QL = ("FROM sessions SHOW sessions, sessions_that_completed_checkout WHERE human_or_bot_session = 'human' "
               "GROUP BY referrer_source, referrer_name, referrer_domain SINCE {since} UNTIL {until} "
               "ORDER BY sessions DESC LIMIT 500")

SHOPIFYQL = """
query AiSessions($q: String!) {
  shopifyqlQuery(query: $q) { parseErrors tableData { columns { name dataType } rows } }
}"""

ORDERS = """
query AiOrders($cursor: String, $q: String!) {
  orders(first: 100, after: $cursor, query: $q, sortKey: CREATED_AT) {
    nodes {
      createdAt
      test
      cancelledAt
      currentTotalPriceSet { shopMoney { amount currencyCode } }
      customerJourneySummary {
        ready
        firstVisit { source referrerUrl landingPage utmParameters { source } }
        lastVisit { source referrerUrl landingPage utmParameters { source } }
      }
    }
    pageInfo { hasNextPage endCursor }
  }
}"""


def missing_scopes(granted: str | None) -> list[str]:
    have = {s.strip() for s in (granted or "").split(",") if s.strip()}
    # write_X implies read_X in Shopify's scope model.
    have |= {"read_" + s[6:] for s in have if s.startswith("write_")}
    return [s for s in NEEDED_SCOPES if s not in have]


# ---------------- reading ----------------

def _rows(admin, since: str, until: str) -> list[dict]:
    data = admin.run(SHOPIFYQL, {"q": SESSIONS_QL.format(since=since, until=until)})["shopifyqlQuery"] or {}
    if data.get("parseErrors"):
        raise ValueError("ShopifyQL refused the sessions query: " + "; ".join(data["parseErrors"]))
    return list(((data.get("tableData") or {}).get("rows")) or [])


def read_sessions(admin, days: int = PERIOD_DAYS) -> tuple[list[dict], list[dict]]:
    """(this period, the period before), as ShopifyQL rows."""
    return _rows(admin, f"-{days}d", "today"), _rows(admin, f"-{2 * days}d", f"-{days + 1}d")


def read_orders(admin, days: int = PERIOD_DAYS, now: datetime | None = None, limit: int = 2000) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=2 * days)).date().isoformat()
    out: list[dict] = []
    cursor = None
    while len(out) < limit:
        page = admin.run(ORDERS, {"cursor": cursor, "q": f"created_at:>={since}"})["orders"]
        out.extend(page.get("nodes") or [])
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]
    return out


# ---------------- summarising ----------------

def _int(v) -> int:
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def _bucket(rows: list[dict]) -> dict:
    """Totals, AI by assistant, and organic search, from ShopifyQL session rows."""
    total = checkouts = 0
    ai: dict[str, dict] = {}
    search = {"sessions": 0, "checkouts": 0}
    for r in rows:
        s, c = _int(r.get("sessions")), _int(r.get("sessions_that_completed_checkout"))
        total += s
        checkouts += c
        label = referrers.classify(domain=r.get("referrer_domain"), name=r.get("referrer_name"))
        if label:
            a = ai.setdefault(label, {"sessions": 0, "checkouts": 0})
            a["sessions"] += s
            a["checkouts"] += c
        elif (r.get("referrer_source") or "").lower() == "search":
            search["sessions"] += s
            search["checkouts"] += c
    return {"sessions": total, "checkouts": checkouts, "ai": ai, "search": search}


def _rate(checkouts: int, sessions: int) -> float | None:
    return round(100 * checkouts / sessions, 2) if sessions else None


def _visit_label(v: dict | None) -> str | None:
    if not v:
        return None
    return referrers.classify(url=v.get("referrerUrl"), utm_source=(v.get("utmParameters") or {}).get("source"),
                              landing_page=v.get("landingPage"), name=v.get("source"))


def order_source(order: dict) -> str | None:
    """'ChatGPT' etc. when the last (else first) visit before the order came from an AI assistant; None otherwise."""
    j = order.get("customerJourneySummary") or {}
    return _visit_label(j.get("lastVisit")) or _visit_label(j.get("firstVisit"))


def summarise(current: list[dict], previous: list[dict], orders: list[dict] | None, days: int = PERIOD_DAYS,
              now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    cur, prev = _bucket(current), _bucket(previous)
    sources = sorted(set(cur["ai"]) | set(prev["ai"]), key=lambda k: -(cur["ai"].get(k, {}).get("sessions", 0)))
    ai_sessions = sum(a["sessions"] for a in cur["ai"].values())
    ai_checkouts = sum(a["checkouts"] for a in cur["ai"].values())
    prev_ai = sum(a["sessions"] for a in prev["ai"].values())

    out = {
        "period_days": days,
        "sessions": {
            "total": cur["sessions"], "ai": ai_sessions, "prev_total": prev["sessions"], "prev_ai": prev_ai,
            "ai_share_pct": round(100 * ai_sessions / cur["sessions"], 1) if cur["sessions"] else 0.0,
            "by_source": [{"source": k, "sessions": cur["ai"].get(k, {}).get("sessions", 0),
                           "prev": prev["ai"].get(k, {}).get("sessions", 0),
                           "checkouts": cur["ai"].get(k, {}).get("checkouts", 0)} for k in sources],
        },
        "conversion": {
            "ai": _rate(ai_checkouts, ai_sessions),
            "search": _rate(cur["search"]["checkouts"], cur["search"]["sessions"]),
            "all": _rate(cur["checkouts"], cur["sessions"]),
        },
        "orders": None,
    }
    if orders is not None:
        start = now - timedelta(days=days)
        prev_start = now - timedelta(days=2 * days)
        tally = {"total": 0, "ai": 0, "revenue_total": 0.0, "revenue_ai": 0.0, "unknown": 0, "prev_ai": 0, "prev_revenue_ai": 0.0}
        by: dict[str, dict] = {}
        currency = None
        for o in orders:
            if o.get("test") or o.get("cancelledAt"):
                continue
            try:
                at = datetime.fromisoformat(o["createdAt"].replace("Z", "+00:00"))
            except (KeyError, ValueError):
                continue
            money = (o.get("currentTotalPriceSet") or {}).get("shopMoney") or {}
            amount = float(money.get("amount") or 0)
            currency = currency or money.get("currencyCode")
            label = order_source(o)
            if at >= start:
                tally["total"] += 1
                tally["revenue_total"] += amount
                if not (o.get("customerJourneySummary") or {}).get("ready"):
                    tally["unknown"] += 1
                if label:
                    tally["ai"] += 1
                    tally["revenue_ai"] += amount
                    b = by.setdefault(label, {"source": label, "orders": 0, "revenue": 0.0})
                    b["orders"] += 1
                    b["revenue"] += amount
            elif at >= prev_start and label:
                tally["prev_ai"] += 1
                tally["prev_revenue_ai"] += amount
        other = tally["total"] - tally["ai"]
        out["orders"] = {
            **{k: (round(v, 2) if isinstance(v, float) else v) for k, v in tally.items()},
            "currency": currency,
            "aov_ai": round(tally["revenue_ai"] / tally["ai"], 2) if tally["ai"] else None,
            "aov_other": round((tally["revenue_total"] - tally["revenue_ai"]) / other, 2) if other else None,
            "by_source": sorted(({**b, "revenue": round(b["revenue"], 2)} for b in by.values()), key=lambda b: -b["revenue"]),
        }
    return out


def collect(admin, granted_scopes: str | None, days: int = PERIOD_DAYS) -> dict:
    """Read and summarise. Parts the token can't reach come back as `missing` instead of failing the rest."""
    missing = missing_scopes(granted_scopes)
    errors: list[str] = []
    current = previous = []
    orders = None
    if "read_reports" not in missing:
        try:
            current, previous = read_sessions(admin, days)
        except Exception as exc:  # noqa: BLE001 - one failed part shouldn't hide the other
            log.info("shopify sessions failed: %s", exc)
            errors.append(f"Visits couldn't be read from Shopify ({exc}).")
    if "read_orders" not in missing:
        try:
            orders = read_orders(admin, days)
        except Exception as exc:  # noqa: BLE001
            log.info("shopify orders failed: %s", exc)
            errors.append(f"Orders couldn't be read from Shopify ({exc}).")
    result = summarise(current, previous, orders, days)
    result["missing_scopes"] = missing
    result["errors"] = errors
    result["has_sessions"] = "read_reports" not in missing and not any(e.startswith("Visits") for e in errors)
    return result
