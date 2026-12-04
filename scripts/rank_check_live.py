"""Check where a site ranks on Google for a few searches, through the same code the weekly re-check uses
(DataForSEO SERP API standard queue: post, then collect). Spend: about $0.0018 per search at depth 30.

    python scripts/rank_check_live.py teamsupply.uk "team kit suppliers uk" "custom football kits"

Uses DATAFORSEO_LOGIN / DATAFORSEO_PASSWORD from the environment (or .env) and a throwaway database,
so it never touches your real data. Prints each search's position and what DataForSEO charged.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["DATABASE_PATH"] = str(Path(tempfile.mkdtemp()) / "rank-check.db")
os.environ["ENABLE_SCHEDULER"] = "0"

from app import config, db  # noqa: E402
from app.intel import dataforseo, store  # noqa: E402


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    domain, keywords = sys.argv[1], sys.argv[2:6]  # at most 4 searches per run
    config.DATABASE_PATH = os.environ["DATABASE_PATH"]
    db.init()
    print(f"Mode: {dataforseo.mode()}  depth: {dataforseo.RANK_DEPTH}  expected cost: ${dataforseo.rank_check_cost(len(keywords)):.4f}")
    posted = dataforseo.post_rank_checks(keywords)
    print(f"Queued {len(posted)} checks; charged ${store.spend_since(1):.4f}")
    waiting = {p["task_id"]: p["keyword"] for p in posted if "items" not in p}
    results = {p["keyword"]: p["items"] for p in posted if "items" in p}
    deadline = time.time() + 20 * 60
    while waiting and time.time() < deadline:
        time.sleep(30)
        for tid, kw in list(waiting.items()):
            items = dataforseo.get_rank_check(tid)
            if items is not None:
                results[kw] = items
                del waiting[tid]
        print(f"  {len(results)} ready, {len(waiting)} still queued")
    for kw in keywords:
        if kw not in results:
            print(f'"{kw}": not back after 20 minutes')
            continue
        rank, url = dataforseo.find_rank(results[kw], domain)
        organic = sum(1 for i in results[kw] if i.get("type") == "organic")
        print(f'"{kw}": {"#" + str(rank) if rank else "not in the top " + str(dataforseo.RANK_DEPTH)}'
              f'{" (" + url + ")" if url else ""}  [{organic} organic results read]')
    print(f"Total charged by DataForSEO for this run: ${store.spend_since(1):.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
