"""The main flow: enter your website -> we learn about it, find competitors,
compare performance, and give advice. Runs in a background thread; the
report page refreshes until it's done."""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from app import ai, crawler, db, seo

log = logging.getLogger(__name__)


def start(token: str, url: str, manual_competitors: list[str] | None = None) -> None:
    threading.Thread(target=run, args=(token, url, manual_competitors), daemon=True).start()


def _safe_profile(url: str) -> dict:
    try:
        return crawler.site_profile(url)
    except Exception as exc:  # noqa: BLE001 - one bad site shouldn't sink the report
        log.info("Profile failed for %s: %s", url, exc)
        return {"url": url, "error": str(exc)}


def run(token: str, url: str, manual_competitors: list[str] | None = None) -> None:
    try:
        domain = crawler.domain_of(url)
        report: dict = {"url": url, "domain": domain, "search_data": seo.enabled(), "notes": []}

        db.update_report(token, progress="Finding your competitors")
        me = {"domain": domain}
        competitors: list[dict] = []
        if seo.enabled():
            try:
                me, competitors = seo.find_competitors(domain)
            except Exception as exc:  # noqa: BLE001
                log.exception("Competitor search failed")
                report["notes"].append(f"Search data unavailable right now ({exc}).")
        else:
            report["notes"].append("Search rankings are off (no DataForSEO key), so add competitors yourself.")

        # Competitors the owner typed in come first, then the ones we found.
        manual = []
        for extra in manual_competitors or []:
            extra_url = crawler.normalise_url(extra)
            d = crawler.domain_of(extra_url)
            if d != domain and all(c["domain"] != d for c in manual):
                found = next((c for c in competitors if c["domain"] == d), {})
                manual.append({**found, "domain": d, "url": extra_url})
        competitors = (manual + [c for c in competitors if c["domain"] not in {m["domain"] for m in manual}])[:6]

        db.update_report(token, progress=f"Reading your site and {len(competitors)} competitor sites")
        sites = [url] + [c.get("url") or f"https://{c['domain']}" for c in competitors]
        with ThreadPoolExecutor(max_workers=4) as pool:
            profiles = list(pool.map(_safe_profile, sites))
        me["site"] = profiles[0]
        for c, prof in zip(competitors, profiles[1:]):
            c["site"] = prof

        if seo.enabled() and competitors:
            db.update_report(token, progress="Comparing keywords")
            try:
                mine = seo.ranked_keywords(domain, limit=300)
                theirs = {c["domain"]: seo.ranked_keywords(c["domain"], limit=100) for c in competitors[:3]}
                report["keyword_gaps"] = seo.keyword_gaps(mine, theirs)
                me["top_keywords"] = sorted(
                    ({"keyword": k, **v} for k, v in mine.items()), key=lambda x: x["volume"] or 0, reverse=True
                )[:10]
            except Exception as exc:  # noqa: BLE001
                log.exception("Keyword comparison failed")
                report["notes"].append(f"Keyword comparison unavailable ({exc}).")

        report["you"] = me
        report["competitors"] = competitors

        db.update_report(token, progress="Writing your advice")
        report["advice"] = ai.advise(
            {k: report.get(k) for k in ("domain", "you", "competitors", "keyword_gaps")}
        )
        db.update_report(token, status="done", progress="Done", data=report)
    except Exception as exc:  # noqa: BLE001
        log.exception("Analysis failed for %s", url)
        db.update_report(token, status="failed", error=str(exc))
