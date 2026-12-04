"""Fill a local database with a made-up account, so the dashboard has something to show.

    DATABASE_PATH=data/demo.db python -m scripts.seed_demo you@example.com

Then sign in as that email (in test mode the sign-in link is shown on screen).
"""

from __future__ import annotations

import sys

from app import db, demo


def seed(email: str) -> None:
    db.init()
    user = db.get_or_create_user(email)
    data = demo.sample_report()
    db.update_store(user["id"], data["url"], "Lumen Hollow")
    db.create_report("demo-report", data["url"], user["id"])
    db.update_report("demo-report", status="done", progress="Done", data=data)
    names = {}
    for c in data["competitors"]:
        cid = db.add_competitor(user["id"], c["url"], c["domain"])
        db.mark_checked(cid, None)
        names[c["domain"]] = cid
    f, s, o = names["fernwickcandles.co.uk"], names["saltmarshandsage.co.uk"], names["theoddwick.co.uk"]
    db.add_changes(f, [
        {"category": "price", "kind": "price_drop", "summary": "Lavender Fields Candle dropped from £28 to £22 (-21%)", "page_url": "https://fernwickcandles.co.uk/products/lavender-fields"},
        {"category": "product", "kind": "new_product", "summary": "New product: Winter Spice Gift Set, £39"},
        {"category": "keywords", "kind": "rank_up", "summary": "Moved up to #3 for 'christmas candle gift' (was #9)"},
    ])
    db.add_changes(s, [
        {"category": "seo", "kind": "title_changed", "summary": "Home page title now leads with 'Vegan Soy Candles'"},
        {"category": "page", "kind": "banner", "summary": "Started a site-wide sale: 20% off everything this weekend"},
    ])
    db.add_changes(o, [
        {"category": "product", "kind": "removed_product", "summary": "Removed: Ocean Melts x12"},
        {"category": "price", "kind": "price_rise", "summary": "Fig & Cassis Candle went up from £14 to £16"},
    ])


if __name__ == "__main__":
    seed(sys.argv[1] if len(sys.argv) > 1 else "owner@example.com")
    print("Seeded.")
