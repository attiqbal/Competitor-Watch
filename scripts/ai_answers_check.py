"""Try the buyer-question AI check on real sites, from reports you already ran (no crawling, small spend).

    python -m scripts.ai_answers_check out-wavesstudios-live/report.json --ask 1 --overviews 3
    python -m scripts.ai_answers_check out-*/report.json --ask 0          # questions + models only, free

For each report: prints the questions generated from the site's own data, then asks the first --ask
questions to ChatGPT and Gemini, and the first --overviews questions to Google (AI Overviews), and
prints who was named and cited, with the cost of each call. Uses DATAFORSEO_* from .env and a
separate database (DATABASE_PATH, default data/ai-check.db). Stops when DataForSEO's balance falls
below --min-balance. Never prints credentials.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

os.environ.setdefault("DATABASE_PATH", "data/ai-check.db")

from app import config, db  # noqa: E402
from app.intel import dataforseo, questions, store, visibility  # noqa: E402


def balance() -> float | None:
    import httpx

    try:
        r = httpx.get("https://api.dataforseo.com/v3/appendix/user_data", auth=(config.DATAFORSEO_LOGIN, config.DATAFORSEO_PASSWORD), timeout=30)
        return float(r.json()["tasks"][0]["result"][0]["money"]["balance"])
    except Exception as exc:  # noqa: BLE001
        print("  (balance unavailable:", exc, ")")
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("reports", nargs="+")
    ap.add_argument("--ask", type=int, default=1, help="questions to ask ChatGPT and Gemini per site")
    ap.add_argument("--overviews", type=int, default=0, help="questions to check in Google AI Overviews per site")
    ap.add_argument("--min-balance", type=float, default=0.03)
    args = ap.parse_args()
    db.init()
    store.init()
    print("mode:", dataforseo.mode())
    if dataforseo.mode() == "live":
        for e in ("chatgpt", "gemini"):
            names = [m["model_name"] for m in dataforseo.llm_models(e)]
            print(f"{e}: {len(names)} models listed, using {dataforseo.pick_model(e)}")
        print("balance: $", balance())

    for path in args.reports:
        data = json.load(open(path))
        data = data.get("data", data)
        domain = data["domain"]
        you = data.get("you") or {}
        site = you.get("site") or {}
        comps = data.get("competitors") or []
        shops = [{"domain": domain, "brand": visibility.brand_name(domain, site.get("title")), "is_you": True}] + [
            {"domain": c["domain"], "brand": visibility.brand_name(c["domain"], (c.get("site") or {}).get("title"))} for c in comps]
        qs = questions.generate(site, domain, data.get("niche") or {}, search_keywords=you.get("top_keywords"),
                                competitors=[s["brand"] for s in shops[1:]], brand_name=shops[0]["brand"])
        print(f"\n== {domain} ({questions.site_kind(site)})")
        print("   old questions:", (data.get("niche") or {}).get("ai_prompts"))
        for q in qs:
            print(f"   [{q['intent']}] {q['text']}")
        if dataforseo.mode() != "live" or not (args.ask or args.overviews):
            continue
        bal = balance()
        if bal is not None and bal < args.min_balance:
            print(f"   stopping: balance ${bal:.3f} is under ${args.min_balance}")
            break
        before = store.spend_since(24)
        texts = [q["text"] for q in qs]
        results = []
        if args.overviews:
            v = visibility.check(shops, texts[: args.overviews], engines=["google_ai_overview"], max_questions=args.overviews)
            results.append(v)
        if args.ask:
            v = visibility.check(shops, texts[: args.ask], engines=["chatgpt", "gemini"], max_questions=args.ask)
            results.append(v)
        for v in results:
            print("   models:", v.get("models"), "errors:", v.get("errors"))
            for p in v["prompts"]:
                for eng, r in p["results"].items():
                    if not r.get("shown"):
                        print(f"   - {eng} | {p['prompt']}: no AI answer shown")
                        continue
                    print(f"   - {eng} | {p['prompt']}")
                    print(f"       named: {r['mentioned']} cited: {r['cited']} pages: {r.get('cited_pages')}")
                    print(f"       brands: {r['brands'][:8]}")
                    print(f"       other sites cited: {r['other_cited'][:8]}")
                    if r.get("fan_out"):
                        print(f"       AI searched: {r['fan_out'][:4]}")
            for s in v["share"]:
                print(f"   share {s['domain']}: {s['mentions']}/{s['answers']}")
            for t in visibility.how_to_get_mentioned(v):
                print(f"   advice: {t['title']}: {t['detail'][:220]}")
        print(f"   cost this site: ${store.spend_since(24) - before:.4f}")
    for row in store.spend_by_path(1):
        print("spend", row["path"], row["calls"], f"${row['cost'] or 0:.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
