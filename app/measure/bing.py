"""Bing Webmaster Tools: search queries through the API, and AI citations from the AI Performance export.

Search queries: the Webmaster API's GetQueryStats with the user's own API key (Bing Webmaster Tools >
Settings > API access). It returns weekly buckets (each dated on a Saturday), so we compare the last 4
weeks with the 4 before.

AI citations (how often Copilot and other Microsoft AI answers cite the site): Bing shows these in its
AI Performance report, but as of Dec 2026 the API has no method for them; the only way out is the Download
button on each table. So the user uploads that CSV here. Bing doesn't document the export's columns, so the
parser looks for a column whose name contains "citation" plus a page/URL, query, topic, intent or date
column, and says plainly when it can't find them. It has been tested on files shaped like Bing's on-screen
tables, not on a real download yet.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timezone

import httpx

API = "https://ssl.bing.com/webmaster/api.svc/json"
TIMEOUT = 30
TRANSPORT: httpx.BaseTransport | None = None


class BingError(RuntimeError):
    pass


def _client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT, transport=TRANSPORT)


def _ms_date(value) -> str | None:
    """'/Date(1399100400000)/' or '/Date(1399100400000-0700)/' -> '2014-05-03'."""
    m = re.search(r"Date\((-?\d+)", str(value or ""))
    if not m:
        return None
    return datetime.fromtimestamp(int(m.group(1)) / 1000, tz=timezone.utc).date().isoformat()


def query_stats(site_url: str, api_key: str) -> list[dict]:
    with _client() as c:
        r = c.get(f"{API}/GetQueryStats", params={"siteUrl": site_url, "apikey": api_key})
    if r.status_code in (401, 403):
        raise BingError("Bing didn't accept that API key for this site.")
    if r.status_code != 200:
        raise BingError(f"Bing Webmaster answered {r.status_code}.")
    body = r.json()
    if isinstance(body, dict) and body.get("ErrorCode"):
        raise BingError(f"Bing Webmaster refused the request: {body.get('Message') or body['ErrorCode']}.")
    return [{"query": d.get("Query"), "date": _ms_date(d.get("Date")), "clicks": int(d.get("Clicks") or 0),
             "impressions": int(d.get("Impressions") or 0), "position": float(d.get("AvgImpressionPosition") or 0)}
            for d in (body.get("d") or []) if d.get("Query")]


def summarise_queries(rows: list[dict], weeks: int = 4, top: int = 15) -> dict:
    dates = sorted({r["date"] for r in rows if r["date"]}, reverse=True)
    cur_d, prev_d = set(dates[:weeks]), set(dates[weeks:2 * weeks])

    def tot(ds):
        rs = [r for r in rows if r["date"] in ds]
        return {"clicks": sum(r["clicks"] for r in rs), "impressions": sum(r["impressions"] for r in rs)}

    agg: dict[str, dict] = {}
    for r in rows:
        if r["date"] in cur_d:
            a = agg.setdefault(r["query"], {"key": r["query"], "clicks": 0, "impressions": 0})
            a["clicks"] += r["clicks"]
            a["impressions"] += r["impressions"]
    return {"weeks": weeks, "from": min(cur_d) if cur_d else None, "to": max(cur_d) if cur_d else None,
            "totals": tot(cur_d), "previous": tot(prev_d),
            "queries": sorted(agg.values(), key=lambda a: (-a["clicks"], -a["impressions"]))[:top]}


# ---------------- AI Performance CSV ----------------

_KEY_KINDS = (("page", ("page", "url")), ("query", ("grounding", "query")), ("topic", ("topic",)), ("intent", ("intent",)),
              ("date", ("date", "day")))


def _num(v) -> float:
    try:
        return float(str(v).replace(",", "").strip() or 0)
    except ValueError:
        return 0.0


def parse_ai_csv(raw: bytes | str, max_rows: int = 5000) -> dict:
    """Read one AI Performance table export. Returns {"kind", "rows": [{"key", "citations"}], "total"} or raises BingError."""
    text = raw.decode("utf-8-sig", errors="replace") if isinstance(raw, bytes) else raw.lstrip("﻿")
    try:
        dialect = csv.Sniffer().sniff(text[:2048], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    headers = [h for h in (reader.fieldnames or []) if h]
    low = {h: h.strip().lower() for h in headers}
    cite_col = next((h for h in headers if "citation" in low[h] and "share" not in low[h] and "%" not in low[h]), None)
    if not cite_col:
        raise BingError("That file has no Citations column. Download a table from Bing Webmaster Tools > AI Performance.")
    kind, key_col = None, None
    for k, words in _KEY_KINDS:
        key_col = next((h for h in headers if h != cite_col and any(w in low[h] for w in words)), None)
        if key_col:
            kind = k
            break
    if not key_col:
        raise BingError("We found citations but not which page, query, topic or date they belong to.")
    rows = []
    for i, r in enumerate(reader):
        if i >= max_rows:
            break
        key = (r.get(key_col) or "").strip()
        if key:
            rows.append({"key": key, "citations": int(_num(r.get(cite_col)))})
    if not rows:
        raise BingError("The file had the right columns but no rows.")
    if kind != "date":
        rows.sort(key=lambda r: -r["citations"])
    return {"kind": kind, "columns": [key_col, cite_col], "rows": rows, "total": sum(r["citations"] for r in rows)}
