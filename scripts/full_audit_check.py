"""Run the full SEO audit (crawl, speed, site checks, optional backlinks) on real sites and print a summary.

    python -m scripts.full_audit_check mocktestroom.com teamsupply.uk --out out-full-audit [--backlinks] [--max-pages 200]

Writes <out>/<domain>.json (the whole audit) and prints score, coverage, Lighthouse scores and every finding.
--backlinks makes one DataForSEO backlinks/summary call per site (paid; needs live mode).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("sites", nargs="+")
    ap.add_argument("--out", default="out-full-audit")
    ap.add_argument("--backlinks", action="store_true")
    ap.add_argument("--max-pages", type=int, default=None)
    ap.add_argument("--seconds", type=float, default=900)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from app.seo import audit

    out = Path(args.out)
    out.mkdir(exist_ok=True)
    for site in args.sites:
        url = site if site.startswith("http") else "https://" + site
        t = time.time()
        res = audit.audit_site(url, crawl=True, with_vitals=True, check_links=True, check_bots=True,
                               with_backlinks=args.backlinks, max_crawl_pages=args.max_pages, crawl_seconds=args.seconds)
        dom = url.split("//")[1].strip("/")
        (out / f"{dom}.json").write_text(json.dumps(res, indent=1, default=str))
        lines = [f"=== {dom}  score {res['score']} ({res['grade']})  coverage {res['coverage']['percent']}%  "
                 f"complete={res['score_complete']}  {time.time() - t:.0f}s"]
        lines.append(f"crawl: {json.dumps(res['crawl'])}")
        lines.append(f"categories: {json.dumps(res['category_scores'])}")
        lh = res.get("lighthouse") or {}
        lines.append("lighthouse: " + json.dumps({k: lh.get(k) for k in ("performance", "seo", "accessibility", "best_practices", "source_label")}))
        lines.append("lighthouse failed: " + json.dumps(lh.get("failed")))
        lines.append("site checks: " + json.dumps(res.get("site_checks"), default=str))
        lines.append(f"backlinks: {res.get('backlinks')}")
        for a in res["coverage"]["areas"]:
            lines.append(f"  [{a['status']}] {a['label']}: {a['detail']}")
        for x in res["findings"]:
            lines.append(f"{x['severity'][:4]:4} {x['rule']:7} pages={x.get('pages_affected')} | {x['title']} | {x['detail'][:220]}")
        text = "\n".join(lines)
        (out / f"{dom}.txt").write_text(text)
        print(text, flush=True)


if __name__ == "__main__":
    sys.path.insert(0, os.getcwd())
    main()
