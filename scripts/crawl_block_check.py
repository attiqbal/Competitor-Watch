"""Live check of how many pages we can read on stores that refuse bots, without and with the
DataForSEO fallback. Only the crawler and SEO audit run (no rankings, no AI), so it costs at most
a few cents of DataForSEO On-Page calls.

    DATABASE_PATH=/tmp/cw-check.db python scripts/crawl_block_check.py teamsupply.uk www.wavesstudios.com

Writes out-crawl-check/<site>-<mode>.json and prints a summary per site.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config, crawler, db, fetch  # noqa: E402
from app.intel import dataforseo, onpage, store  # noqa: E402
from app.seo import audit  # noqa: E402


def run(site: str, fallback: bool) -> dict:
    os.environ["ONPAGE_FALLBACK"] = "1" if fallback else "0"
    fetch.clear_state()
    onpage.reset()
    url = crawler.normalise_url(site)
    spent = store.spend_since(1)
    t = time.time()
    with fetch.run_scope():
        prof = crawler.site_profile(url, limit=8)
        res = audit.audit_site(url, with_vitals=False, check_links=False)
    out = {
        "site": site, "fallback": fallback, "seconds": round(time.time() - t),
        "dataforseo_usd": round(store.spend_since(1) - spent, 5),
        "products_in_sitemap": prof["product_count"],
        "products_read_by_us": sum(1 for p in prof["sample_products"] if not p.get("source")),
        "products_via_dataforseo": prof["products_via_dataforseo"],
        "products_refused": prof["products_refused"],
        "prices": [(p["name"], p["price"], p.get("source") or "us") for p in prof["sample_products"]],
        "audit_score": res["score"], "audit_partial": res["partial"],
        "audit_pages": [(p["url"], p["status"], p.get("checked"), p.get("source") or "us") for p in res["pages"]],
        "signed": bool(fetch.owner_signature(urlparse(url).netloc)),
    }
    return out


def main() -> None:
    sys.stdout.reconfigure(line_buffering=True)
    db.init()
    print("User-Agent:", config.USER_AGENT, "| DataForSEO mode:", dataforseo.mode())
    outdir = Path("out-crawl-check")
    outdir.mkdir(exist_ok=True)
    for site in sys.argv[1:]:
        for fb in (False, True):
            r = run(site, fb)
            (outdir / f"{site.replace('/', '_').replace(':', '_')}-{'fallback' if fb else 'ours-only'}.json").write_text(json.dumps(r, indent=1))
            print(json.dumps(r, indent=1))
            time.sleep(float(os.environ.get("CHECK_PAUSE", "70")))  # let the store's 60s rate-limit window pass between runs


if __name__ == "__main__":
    main()
