"""Run the SEO + AEO audit on real sites and print a short summary (no API keys needed).

    python scripts/real_site_check.py mocktestroom.com teamsupply.uk --out out-check

Writes <out>/<domain>.json (the full audit) and prints scores, pages, refused pages, crawler verdicts
and the top fixes, so a run on real sites can be compared with what the site really does.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.seo import audit_site  # noqa: E402


def main() -> None:
    sys.stdout.reconfigure(line_buffering=True)  # show progress when piped through tee
    ap = argparse.ArgumentParser()
    ap.add_argument("sites", nargs="+")
    ap.add_argument("--out", default="out-check")
    ap.add_argument("--check-bots", action="store_true", help="request the home page as AI search bots (only for sites you own)")
    ap.add_argument("--vitals", action="store_true", help="also call PageSpeed Insights (needs PAGESPEED_API_KEY)")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(exist_ok=True)
    for site in args.sites:
        url = site if "://" in site else "https://" + site
        t = time.time()
        print(f"Auditing {site}...")
        res = audit_site(url, check_bots=args.check_bots, with_vitals=args.vitals and bool(os.environ.get("PAGESPEED_API_KEY")))
        secs = round(time.time() - t)
        (out / f"{site.replace('/', '_')}.json").write_text(json.dumps(res, indent=1, default=str))
        a = res["aeo"]
        print(f"\n=== {site}  ({secs}s)")
        print(f"kind={res['site_kind']} platform={res['platform']}  SEO {res['score']} ({res['grade']})  AEO {a['score']} ({a['grade']})")
        for p in res["pages"]:
            state = f"SEO {p['score']} AEO {p['aeo_score']}" if p.get("checked") else f"NOT CHECKED ({p.get('note')})"
            print(f"  [{p['status']}] {p['type']:<10} {p['url']}  {state}")
        print("  AEO categories:", {v["label"]: v["score"] for v in a["categories"].values()})
        print("  crawlers:", ", ".join(f"{c['bot']}={'ok' if c['allowed'] else 'BLOCKED'}" + (f"/{c['http_status']}" if c.get("http_status") else "")
                                       for c in a["crawlers"]))
        print("  SEO findings:")
        for x in res["findings"]:
            if x["severity"] != "info":
                print(f"    {x['severity']:<8} {x['rule']} {x['title']}  [{x['page_type']}]")
        print("  AEO findings:")
        for x in a["findings"]:
            print(f"    {x['severity']:<8} {x['rule']} {x['title']}  [{x['page_type']}]")


if __name__ == "__main__":
    main()
