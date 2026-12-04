"""Run only competitor discovery on real sites and print who was picked, set aside and why.

    DATAFORSEO_MODE=live DATABASE_PATH=data/live.db python scripts/find_competitors.py wavesstudios.com --max-spend 0.06

Much cheaper than a full report (no keyword gaps, backlinks or AI answers): roughly $0.05-0.07 a site (live run, Dec 2026: teamsupply.uk cost about $0.06), and
anything already in the database's cache is free. --max-spend stops paid calls once this run has spent that much.
Writes <out>/<domain>.json with the niche, market searches, candidates and exclusions.
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import crawler  # noqa: E402
from app.intel import dataforseo, discovery, niche as niche_mod, store  # noqa: E402


def main() -> None:
    sys.stdout.reconfigure(line_buffering=True)
    ap = argparse.ArgumentParser()
    ap.add_argument("sites", nargs="+")
    ap.add_argument("--out", default="out-competitors")
    ap.add_argument("--max-spend", type=float, default=0.10, help="USD this run may spend, across all sites")
    ap.add_argument("--read-sites", action="store_true", help="also read the top candidates' sites (free, slower)")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(exist_ok=True)
    start = store.spend_since(24)
    # The client stops at the daily budget; set it so this run can't pass --max-spend.
    config_budget = start + args.max_spend
    dataforseo.daily_budget = lambda: config_budget
    print(f"Mode: {dataforseo.mode()}. Spent in the last 24h before this run: ${start:.3f}. This run may spend ${args.max_spend:.2f}.")

    for site in args.sites:
        url = crawler.normalise_url(site)
        domain = crawler.domain_of(url)
        print(f"\n=== {domain}")
        try:
            me = crawler.site_profile(url, limit=8)
        except Exception as exc:  # noqa: BLE001
            me = {"url": url, "error": str(exc)}
        print(f"Read: {len(me.get('product_names') or [])} product names from the sitemap, "
              f"{len(me.get('sample_products') or [])} product pages{' (error: ' + me['error'] + ')' if me.get('error') else ''}")
        rankings = {}
        overview = {}
        try:
            rankings = dataforseo.ranked_keywords(domain, limit=300)
            overview = dataforseo.overview(domain)
        except dataforseo.BudgetExceeded as exc:
            print("Budget:", exc)
        kws = sorted(({"keyword": k, **v} for k, v in rankings.items()), key=lambda x: -(x.get("volume") or 0))[:30]
        niche = niche_mod.detect(me, domain, kws)
        print(f"Sells: {niche['label']} | product kinds: {niche.get('product_phrases')}")
        try:
            found = discovery.gather(domain, niche, [], my_rankings=rankings, my_traffic=overview.get("traffic"))
        except dataforseo.BudgetExceeded as exc:
            print("Budget:", exc)
            continue
        cands = found["candidates"]
        if args.read_sites:
            top = cands[:8]
            with ThreadPoolExecutor(max_workers=4) as pool:
                profiles = list(pool.map(lambda c: _profile(f"https://{c['domain']}"), top))
            for c, prof in zip(top, profiles):
                c["site"] = prof
                c["niche"] = niche_mod.detect(prof, c["domain"]) if not prof.get("error") else {}
            sells = bool(me.get("product_count") or me.get("products_with_price_data"))
            picked = discovery.finalize(top, niche, len(found["serps"]), limit=5, you_sell_online=sells)
        else:
            picked = cands[:5]
            for c in picked:
                c["why_competitor"] = discovery.explain(c, niche, len(found["serps"]))
        print("Market searches:", ", ".join(found["market_keywords"][:12]))
        print("Picked:")
        for c in picked:
            print(f"  {c['domain']:28} visits={c.get('traffic')!s:>9} score={c.get('relevance', round(c['prescore'] * 100))} "
                  f"by={'+'.join(c['found_by'])} | {c.get('why_competitor')}")
        picked_set = {c["domain"] for c in picked}
        print("Runners-up:", ", ".join([c["domain"] for c in cands if c["domain"] not in picked_set][:8]))
        print("Set aside:")
        for e in found["excluded"][:15]:
            print(f"  {e['domain']:28} {e['reason']}")
        for err in found["errors"]:
            print("  note:", err)
        (out / f"{domain}.json").write_text(json.dumps({
            "niche": niche, "market_keywords": found["market_keywords"], "picked": picked,
            "candidates": cands[:30], "excluded": found["excluded"], "errors": found["errors"],
        }, indent=1, default=str))
    print(f"\nThis run spent ${store.spend_since(24) - start:.3f}.")


def _profile(url: str) -> dict:
    try:
        return crawler.site_profile(url, limit=6)
    except Exception as exc:  # noqa: BLE001
        return {"url": url, "error": str(exc)}


if __name__ == "__main__":
    main()
