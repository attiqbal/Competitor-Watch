"""Core Web Vitals, Lighthouse scores and image weight.

Sources, in order:
1. Google's PageSpeed Insights API (Lighthouse run by Google, plus field data from real Chrome users when
   Google has it). Free; set PAGESPEED_API_KEY, because the keyless shared quota is usually used up.
2. Lighthouse installed next to the app (`npm install lighthouse` in the app folder, or `lighthouse` on PATH,
   or LIGHTHOUSE_CMD), using the machine's Chrome. Lab data only.
If neither works the audit says speed was NOT measured; it is never scored as "fine".
Docs: https://developers.google.com/speed/docs/insights/v5/get-started
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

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
    out["lighthouse"] = lighthouse_summary(lh) if lh else None
    return out


CATS = ("performance", "accessibility", "best-practices", "seo")


def lighthouse_summary(lh: dict) -> dict:
    """Category scores, lab timings, speed opportunities and every failed audit, from a Lighthouse result."""
    audits = lh.get("audits") or {}
    cats = lh.get("categories") or {}
    out: dict = {"version": lh.get("lighthouseVersion"), "failed": {}, "opportunities": []}
    for c in CATS:
        sc = (cats.get(c) or {}).get("score")
        out[c.replace("-", "_")] = round(sc * 100) if sc is not None else None
        failed = []
        for ref in (cats.get(c) or {}).get("auditRefs") or []:
            a = audits.get(ref.get("id")) or {}
            if c == "performance" or ref.get("weight", 0) <= 0 and c != "seo":
                continue
            if a.get("scoreDisplayMode") in ("manual", "notApplicable", "informative", "error") or a.get("score") is None:
                continue
            if a["score"] < 0.9:
                failed.append({"id": ref["id"], "title": a.get("title") or ref["id"]})
        out["failed"][c] = failed
    num = lambda k: (audits.get(k) or {}).get("numericValue")  # noqa: E731
    out.update(fcp_ms=num("first-contentful-paint"), lcp_lab_ms=num("largest-contentful-paint"), tbt_ms=num("total-blocking-time"),
               si_ms=num("speed-index"), ttfb_ms=num("server-response-time"), total_kb=round((num("total-byte-weight") or 0) / 1024) or None)
    for k, a in audits.items():
        d = a.get("details") or {}
        saving = d.get("overallSavingsMs") or (a.get("metricSavings") or {}).get("LCP") or (a.get("metricSavings") or {}).get("FCP")
        if (d.get("type") == "opportunity" or a.get("metricSavings")) and a.get("score") is not None and a["score"] < 0.9 and saving:
            out["opportunities"].append({"id": k, "title": a.get("title") or k, "savings_ms": round(saving)})
    out["opportunities"].sort(key=lambda o: -o["savings_ms"])
    out["opportunities"] = out["opportunities"][:10]
    return out


def fetch(url: str, strategy: str = "mobile", timeout: float = 120) -> dict | None:
    return measure(url, strategy, timeout)[0]


def measure(url: str, strategy: str = "mobile", timeout: float = 120, local: bool = True) -> tuple[dict | None, str]:
    """(result, how) where how says what was used, or why nothing could be measured."""
    if config.env("SEO_OUTSIDE_CHECKS", "1") == "0":
        return None, "outside checks are turned off (SEO_OUTSIDE_CHECKS=0)"
    params = [("url", url), ("strategy", strategy)] + [("category", c.upper().replace("-", "_")) for c in CATS]
    key = config.env("PAGESPEED_API_KEY")
    if key:
        params.append(("key", key))
    why = ""
    try:
        resp = httpx.get(ENDPOINT, params=params, timeout=timeout)
        if resp.status_code == 429:
            why = "Google's PageSpeed service refused (shared quota used up" + (")" if key else "; add a free PAGESPEED_API_KEY)")
        else:
            resp.raise_for_status()
            out = parse(resp.json())
            out["measured_by"] = "PageSpeed Insights"
            if out.get("lighthouse"):
                out["lighthouse"]["source_label"] = "Google PageSpeed Insights (Lighthouse, mobile)"
            return out, "PageSpeed Insights"
    except Exception as exc:  # noqa: BLE001 - speed is measured when possible; never fail the audit
        log.info("PageSpeed failed for %s: %s", url, exc)
        why = f"Google's PageSpeed service failed ({type(exc).__name__})"
    if not local:
        return None, why  # the caller runs local Lighthouse itself, one page at a time, when nothing else is running
    got = run_local_lighthouse(url, strategy)
    if got:
        return got, "Lighthouse on this machine"
    return None, why + ("; no local Lighthouse installed" if lighthouse_cmd() is None else "; local Lighthouse also failed")


def lighthouse_cmd() -> list[str] | None:
    if config.env("LIGHTHOUSE", "auto") == "off":
        return None
    if config.env("LIGHTHOUSE_CMD"):
        return config.env("LIGHTHOUSE_CMD").split()
    here = Path(__file__).resolve().parents[2] / "node_modules" / ".bin" / "lighthouse"
    if here.exists():
        return [str(here)]
    found = shutil.which("lighthouse")
    return [found] if found else None


_LOCAL_LOCK = threading.Lock()  # Lighthouse simulates a slow phone: two runs at once skew each other's numbers


def run_local_lighthouse(url: str, strategy: str = "mobile", timeout: float = 150) -> dict | None:
    cmd = lighthouse_cmd()
    if not cmd:
        return None
    runs_wanted = max(1, int(config.env("LIGHTHOUSE_RUNS", "3")))
    with _LOCAL_LOCK:
        runs = [r for r in (_run_local(cmd, url, strategy, timeout) for _ in range(runs_wanted)) if r]
    return median_run(runs)


def median_run(runs: list[dict]) -> dict | None:
    """Lab scores swing from run to run (CPU, network). Like Lighthouse's own advice and PageSpeed's lab data,
    report the run with the median performance score, and keep every run's score so the spread is visible."""
    if not runs:
        return None
    perf = lambda r: (r.get("lighthouse") or {}).get("performance")  # noqa: E731
    scored = sorted((r for r in runs if perf(r) is not None), key=perf)
    pick = scored[(len(scored) - 1) // 2] if scored else runs[0]
    if pick.get("lighthouse") is not None:
        pick["lighthouse"]["runs"] = len(runs)
        pick["lighthouse"]["performance_runs"] = [perf(r) for r in runs]
        if len(runs) > 1:
            pick["lighthouse"]["source_label"] = f"Lighthouse (lab test on this machine, mobile, median of {len(runs)} runs)"
    return pick


def _run_local(cmd: list[str], url: str, strategy: str, timeout: float) -> dict | None:
    with tempfile.TemporaryDirectory() as tmp:
        out_path = os.path.join(tmp, "lh.json")
        args = cmd + [url, "--quiet", "--output=json", f"--output-path={out_path}", "--chrome-flags=--headless=new --no-sandbox",
                      "--only-categories=" + ",".join(CATS), "--max-wait-for-load=45000"]
        if strategy == "desktop":
            args.append("--preset=desktop")
        try:
            subprocess.run(args, timeout=timeout, capture_output=True, check=False)
            with open(out_path) as fh:
                lh = json.load(fh)
        except Exception as exc:  # noqa: BLE001
            log.info("Local Lighthouse failed for %s: %s", url, exc)
            return None
    if lh.get("runtimeError"):
        log.info("Local Lighthouse error for %s: %s", url, lh["runtimeError"])
        return None
    out = parse({"lighthouseResult": lh})
    out["measured_by"] = "Lighthouse on this machine"
    if out.get("lighthouse"):
        out["lighthouse"]["source_label"] = "Lighthouse (lab test on this machine, mobile)"
    return out
