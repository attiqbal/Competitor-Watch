"""The main flow: enter your website -> we learn about it, find competitors,
compare performance, and give advice. Runs in a background thread; the
report page refreshes until it's done. The work itself is in app/intel/report.py."""

from __future__ import annotations

import logging
import threading

from app import crawl_access, db, fetch
from app.intel import report as intel_report

log = logging.getLogger(__name__)


def start(token: str, url: str, manual_competitors: list[str] | None = None) -> None:
    threading.Thread(target=run, args=(token, url, manual_competitors), daemon=True).start()


def run(token: str, url: str, manual_competitors: list[str] | None = None,
        removed: list[str] | None = None, confirmed: bool = False) -> None:
    try:
        row = db.get_report(token) or {}
        # The account's own Shopify crawler-access signatures, used only inside this report (app/fetch.py).
        with fetch.run_scope(signatures=crawl_access.for_user(row.get("user_id"))):
            report = intel_report.run(url, manual_competitors, progress=lambda msg: db.update_report(token, progress=msg),
                                      removed=removed, confirmed=confirmed)
        db.update_report(token, status="done", progress="Done", data=report)
        owner = (db.get_report(token) or {}).get("user_id")
        if owner:
            from app import progress

            progress.record_report(owner, token, report)
    except Exception as exc:  # noqa: BLE001
        log.exception("Analysis failed for %s", url)
        db.update_report(token, status="failed", error=str(exc))
