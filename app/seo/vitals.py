"""Core Web Vitals and image weight from Google's PageSpeed Insights API.

Field data (real Chrome users, from CrUX) when Google has it; lab data otherwise.
Works without a key at low volume; set PAGESPEED_API_KEY for production (free).
Docs: https://developers.google.com/speed/docs/insights/v5/get-started
"""

from __future__ import annotations

import logging

import httpx

from app import config

log = logging.getLogger(__name__)
ENDPOINT = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"

# Google's thresholds: (good upper bound, poor lower bound)
THRESHOLDS = {"lcp_ms": (2500, 4000), "inp_ms": (200, 500), "cls": (0.1, 0.25)}


def rate(metric: str, value) -> str | None:
    if value is None:
        return None
    good, poor = THRESHOLDS[metric]
    return "good" if value <= good else "poor" if value > poor else "needs_improvement"


def parse(body: dict) -> dict:
    """Pull the numbers we use out of a PageSpeed response."""
    out: dict = {"source": None, "lcp_ms": None, "inp_ms": None, "cls": None, "performance": None, "heavy_images": []}
    field = (body.get("loadingExperience") or {}).get("metrics") or {}
    if field:
        out["source"] = "field"
        out["lcp_ms"] = (field.get("LARGEST_CONTENTFUL_PAINT_MS") or {}).get("percentile")
        out["inp_ms"] = (field.get("INTERACTION_TO_NEXT_PAINT") or {}).get("percentile")
        cls = (field.get("CUMULATIVE_LAYOUT_SHIFT_SCORE") or {}).get("percentile")
        out["cls"] = cls / 100 if cls is not None else None
    lh = body.get("lighthouseResult") or {}
    audits = lh.get("audits") or {}
    perf = ((lh.get("categories") or {}).get("performance") or {}).get("score")
    out["performance"] = round(perf * 100) if perf is not None else None
    if out["source"] is None and audits:
        out["source"] = "lab"
        out["lcp_ms"] = (audits.get("largest-contentful-paint") or {}).get("numericValue")
        out["cls"] = (audits.get("cumulative-layout-shift") or {}).get("numericValue")
        # INP needs real users; lab has no equivalent, Total Blocking Time is the closest proxy.
    heavy = {}
    for key in ("modern-image-formats", "uses-optimized-images", "uses-responsive-images"):
        for item in ((audits.get(key) or {}).get("details") or {}).get("items") or []:
            url = item.get("url")
            if url and ((item.get("totalBytes") or 0) > 300_000 or key == "modern-image-formats"):
                heavy.setdefault(url, {"url": url, "kb": round((item.get("totalBytes") or 0) / 1024), "issue": key})
    out["heavy_images"] = list(heavy.values())[:10]
    for m in ("lcp_ms", "inp_ms", "cls"):
        out[m.split("_")[0] + "_rating"] = rate(m, out[m])
    return out


def fetch(url: str, strategy: str = "mobile", timeout: float = 90) -> dict | None:
    params = {"url": url, "strategy": strategy, "category": "performance"}
    key = config.env("PAGESPEED_API_KEY")
    if key:
        params["key"] = key
    try:
        resp = httpx.get(ENDPOINT, params=params, timeout=timeout)
        resp.raise_for_status()
        return parse(resp.json())
    except Exception as exc:  # noqa: BLE001 - vitals are a bonus; never fail the audit
        log.info("PageSpeed failed for %s: %s", url, exc)
        return None
