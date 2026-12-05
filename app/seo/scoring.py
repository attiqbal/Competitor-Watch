"""Site score with coverage: what was measured, what wasn't, and a score built only from what was.

Score: each category starts at 100 and loses points per issue, by severity and by how much of the site it affects
(an issue on 1 of 200 pages costs less than the same issue on every page). The site score is the weighted mean of
the categories that were measured. A category that couldn't be measured (no speed data, no backlink data) is left
out of the score and listed under coverage; it is never counted as a pass.

Coverage: a list of measurement areas, each "measured", "partial" or "not measured" with the reason and how to
turn it on. `complete` is True only when every area was fully measured. The report shows the coverage next to the
score, so a score of 100 can never stand for "we didn't look".
"""

from __future__ import annotations

import re
from statistics import median

from app.seo import rules

WEIGHTS = {
    "Indexability": 16, "Site structure": 10, "Content": 14, "Speed": 12, "Technical": 8, "Security": 6, "Links": 7,
    "Images": 5, "Structured data": 5, "Ecommerce": 6, "Accessibility": 5, "Social": 2, "Authority": 8,
    "AI readiness": 0,  # scored in the separate AI-search score, so it isn't counted twice
}
BASE = {rules.CRITICAL: 35, rules.WARNING: 15, rules.TIP: 5, rules.INFO: 0}


def aggregate(per_page: list[tuple[str, str, list[dict]]], site_level: list[dict]) -> list[dict]:
    """Merge findings across pages: one entry per issue with pages_affected and example pages.
    per_page: [(url, page_type, findings)]; site_level: findings about the whole site (url = site)."""
    merged: dict[tuple, dict] = {}
    for url, ptype, found in per_page:
        for x in found:
            key = (x["rule"], x["severity"], re.sub(r"\d[\d,.]*", "N", x["title"]))
            m = merged.get(key)
            if m is None:
                merged[key] = m = {**x, "url": url, "page_type": ptype, "pages_affected": 0, "examples": []}
            m["pages_affected"] += 1
            if len(m["examples"]) < 10:
                m["examples"].append(url)
    out = list(merged.values())
    for x in site_level:
        out.append({**x, "pages_affected": None, "examples": [], "site_wide": True})
    order = {rules.CRITICAL: 0, rules.WARNING: 1, rules.TIP: 2, rules.INFO: 3}
    out.sort(key=lambda x: (order[x["severity"]], -(x["pages_affected"] or 10**6), x["rule"]))
    return out


def category_scores(findings: list[dict], pages_checked: int, measured: set[str]) -> dict[str, int | None]:
    scores: dict[str, float] = {c: 100.0 for c in WEIGHTS}
    for x in findings:
        cat = x["category"]
        if cat not in scores:
            continue
        if x.get("pages_affected"):
            spread = 0.5 + 0.5 * min(1.0, x["pages_affected"] / max(1, pages_checked))
        else:
            spread = 1.0
        scores[cat] -= BASE.get(x["severity"], 0) * spread
    return {c: (max(0, round(s)) if c in measured else None) for c, s in scores.items()}


def site_score(cats: dict[str, int | None], kind: str) -> int:
    parts = [(WEIGHTS[c], s) for c, s in cats.items() if s is not None and WEIGHTS[c] and not (c == "Ecommerce" and kind != "shop")]
    total = sum(w for w, _ in parts)
    return round(sum(w * s for w, s in parts) / total) if total else 0


def authority_findings(backlinks: dict | None, competitor_refdomains: list[int] | None = None) -> list[rules.Finding]:
    if not backlinks:
        return []
    rd = int(backlinks.get("referring_domains") or 0)
    out = []
    rivals = [int(x) for x in competitor_refdomains or [] if x]
    med = median(rivals) if rivals else None
    if rd < 10:
        out.append(rules.Finding("OFF-02", rules.WARNING, f"Very few sites link to you ({rd} referring domain{'s' if rd != 1 else ''})",
                                 "Links from other websites are still one of Google's strongest signals of trust. With under 10 "
                                 "linking sites, most pages struggle to reach page one for competitive searches." +
                                 (f" Your competitors have a median of {med:.0f}." if med else ""),
                                 "Get listed in reputable directories and review sites, ask partners and suppliers to link, and "
                                 "publish data or free tools other sites want to cite."))
    elif med and med >= 2 * rd and med >= 20:
        out.append(rules.Finding("OFF-02", rules.WARNING, f"Competitors have far more linking sites ({med:.0f} vs your {rd})",
                                 "The median competitor has at least twice as many referring domains, which makes it hard to "
                                 "outrank them on the same searches.",
                                 "Close the gap with partner links, PR, guest articles and listings where your competitors appear."))
    elif rd < 30:
        out.append(rules.Finding("OFF-02", rules.TIP, f"Few sites link to you ({rd} referring domains)",
                                 "More links from relevant, trusted sites would help every page rank.",
                                 "Keep earning links: directories, partners, PR, useful free resources."))
    return out


def coverage(*, kind: str, crawl: dict | None, sample_pages: int, refused_pages: int, speed: dict | None, speed_reason: str,
             lighthouse: bool, site_facts: dict | None, backlinks_measured: bool, backlinks_reason: str,
             links_checked: str) -> dict:
    """Areas and whether each was measured. weight = share of the overall picture."""
    areas = []

    def add(key, label, weight, status, detail, enable="", fraction=None):
        areas.append({"key": key, "label": label, "weight": weight, "status": status, "detail": detail, "how_to_enable": enable,
                      "fraction": fraction})

    if crawl and crawl.get("finished"):
        add("pages", "Pages crawled", 20, "measured", f"All {crawl['html_pages']} pages found by following links and the sitemap.")
    elif crawl:
        add("pages", "Pages crawled", 20, "partial",
            f"{crawl['html_pages']} pages crawled of {crawl['discovered']} found; stopped because {crawl['stopped_because']}. "
            "Issues on pages we didn't reach aren't in the score.",
            "Raise SEO_CRAWL_MAX_PAGES, or allow our crawler (crawler-access signature) if the site rate-limited it.",
            fraction=min(0.9, crawl["html_pages"] / max(1, crawl["discovered"])))
    else:
        add("pages", "Pages crawled", 20, "partial", f"Sample of {sample_pages} main pages only (full crawl not run).",
            "Run the full audit on your own site.")
    if refused_pages:
        areas[-1]["detail"] += f" {refused_pages} page(s) refused us (rate limit or bot protection) and are left out."
    add("onpage", "On-page checks (titles, headings, content, images, links)", 15, "measured", "Every crawled page.")
    if speed and lighthouse:
        src = speed.get("measured_by") or "PageSpeed Insights"
        field = speed.get("source") == "field"
        add("speed", "Speed and Core Web Vitals", 15, "measured",
            f"{src}: Lighthouse scores" + (" and real-visitor Core Web Vitals from Chrome users." if field else
                                           ". Google has no real-visitor data for this site yet (needs more traffic), so this is a lab test."))
    elif speed:
        add("speed", "Speed and Core Web Vitals", 15, "partial", "Core Web Vitals only; Lighthouse scores were unavailable.")
    else:
        add("speed", "Speed and Core Web Vitals", 15, "not_measured", f"Not measured: {speed_reason or 'speed test was off'}.",
            "Add a free PAGESPEED_API_KEY (Google Cloud console > PageSpeed Insights API), or install Lighthouse next to the app.")
    add("a11y", "Mobile and accessibility", 8, "measured" if lighthouse else "partial",
        "HTML checks plus Lighthouse (contrast, tap targets, font sizes)." if lighthouse else
        "HTML checks only (labels, names, zoom, frames). Colour contrast, tap targets and font sizes need Lighthouse.",
        "" if lighthouse else "Turn on the speed test (PageSpeed key or local Lighthouse); it measures these too.")
    add("links", "Broken links and redirects", 10, "measured" if links_checked == "all" else "partial",
        "Every internal link found in the crawl was followed." if links_checked == "all" else
        f"Internal links checked: {links_checked}.", "" if links_checked == "all" else "Run the full crawl.")
    sf = site_facts or {}
    https_ok = sf.get("tls") is not None or not str(sf.get("base", "")).startswith("https://")
    add("security", "HTTPS, certificate and security headers", 7, "measured" if https_ok and site_facts else "partial",
        "Certificate, protocol, HTTP/2, security headers, www and http redirects." if https_ok and site_facts else
        "Headers checked; the certificate couldn't be read from this machine.")
    add("sitewide", "robots.txt, sitemap, soft-404 test", 5, "measured" if site_facts else "not_measured",
        "Validated." if site_facts else "Not run.")
    add("schema", "Structured data", 5, "measured", "Google's required and recommended fields for each rich-result type.")
    age = sf.get("domain_age")
    if backlinks_measured and age:
        add("authority", "Authority (backlinks, domain age)", 15, "measured", "Referring domains from DataForSEO; domain age from RDAP.")
    elif backlinks_measured or age:
        add("authority", "Authority (backlinks, domain age)", 15, "partial",
            ("Domain age only. Backlinks not measured: " + backlinks_reason) if age else "Backlinks only; domain age lookup failed.",
            "Connect DataForSEO (live mode) to measure backlinks." if not backlinks_measured else "")
    else:
        add("authority", "Authority (backlinks, domain age)", 15, "not_measured", "Not measured: " + (backlinks_reason or "no data source."),
            "Connect DataForSEO (live mode).")
    total = sum(a["weight"] for a in areas)
    def share(a):
        if a["status"] == "measured":
            return 1.0
        if a["status"] == "partial":
            return a["fraction"] if a.get("fraction") is not None else 0.5
        return 0.0
    got = sum(a["weight"] * share(a) for a in areas)
    return {
        "percent": round(100 * got / total),
        "complete": all(a["status"] == "measured" for a in areas),
        "areas": areas,
        "not_measured": [a for a in areas if a["status"] != "measured"],
        "out_of_scope": [
            "Google's own index status and real search queries (connect Google Search Console).",
            "Pages behind logins or only reachable through site search.",
        ],
    }
