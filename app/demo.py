"""A made-up sample report, used for the "See a sample report" link and for screenshots.

All stores and numbers here are fictional.
"""

from __future__ import annotations


def _site(title, desc, h1, products, low, med, high, checked=8, priced=8):
    return {
        "title": title, "meta_description": desc, "h1": h1, "noindex": False,
        "product_count": products, "price_low": low, "price_median": med, "price_high": high,
        "currency": "GBP", "products_checked": checked, "products_with_price_data": priced,
    }


def _audit(score, cats, findings):
    return {
        "score": score, "rule_version": "sample", "category_scores": cats,
        "counts": {"critical": sum(f["severity"] == "critical" for f in findings),
                   "warning": sum(f["severity"] == "warning" for f in findings),
                   "tip": sum(f["severity"] == "tip" for f in findings), "info": 0},
        "findings": findings,
        "vitals": {"lcp_ms": 3400, "inp_ms": 180, "cls": 0.04, "lcp_rating": "needs-improvement",
                   "inp_rating": "good", "cls_rating": "good", "performance": 61, "source": "sample"},
    }


def _aeo(score, cats, findings=(), blocked=()):
    """Sample AI-search readiness block, the shape app/seo/aeo.py's summarise() returns."""
    labels = {"access": ("Can AI tools reach it", 30), "answers": ("Easy to quote", 25), "trust": ("Trust signals", 20),
              "entity": ("Clear about who you are", 15), "facts": ("Facts and sources", 10)}
    search = {"OAI-SearchBot": "ChatGPT search", "Claude-SearchBot": "Claude search", "PerplexityBot": "Perplexity",
              "Bingbot": "Bing and Microsoft Copilot", "Googlebot": "Google Search, AI Overviews and AI Mode"}
    return {
        "score": score, "grade": "Good" if score >= 85 else "Needs work" if score >= 60 else "Poor",
        "categories": {k: {"label": v[0], "weight": v[1], "score": cats[i], "issues": 0} for i, (k, v) in enumerate(labels.items())},
        "findings": list(findings),
        "crawlers": [{"bot": b, "powers": w, "kind": "search", "allowed": b not in blocked, "http_status": 200} for b, w in search.items()]
        + [{"bot": "GPTBot", "powers": "OpenAI model training", "kind": "training", "allowed": False, "http_status": None}],
        "llms_txt": False,
        "note": "A readiness checklist, not a forecast of AI citations.",
    }


YOU_AEO = _aeo(58, [70, 45, 60, 55, 70], [
    {"rule": "AEO-01", "severity": "warning", "category": "Answer engines", "title": "robots.txt blocks AI search crawlers",
     "detail": "Blocked: PerplexityBot (Perplexity). It decides whether Perplexity can read and cite your pages.",
     "fix": "Add an 'Allow: /' group for PerplexityBot in robots.txt.", "fix_platform": "Online Store > Themes > Edit code > robots.txt.liquid."},
    {"rule": "AEO-03", "severity": "warning", "category": "Answer engines", "title": "No opening paragraph that sums up the page",
     "detail": "AI answers usually quote a short, plain statement near the top of a page.",
     "fix": "Open with 1-2 sentences that say what you make, who it's for and the key fact (hand-poured in Devon, 40-hour burn)."},
    {"rule": "AEO-10", "severity": "warning", "category": "Answer engines", "title": "No structured data saying who you are",
     "detail": "Organization data gives AI tools your official name, logo and social profiles.",
     "fix": "Add Organization JSON-LD with name, url, logo and sameAs links.", "fix_platform": "Set your logo and social links in Theme settings."},
    {"rule": "AEO-04", "severity": "tip", "category": "Answer engines", "title": "No headings phrased as questions",
     "detail": "None of your collection headings asks the question a shopper would ask.",
     "fix": "Turn one or two headings into questions, e.g. \"How long does a soy candle burn?\"."},
], blocked=("PerplexityBot",))


YOU_COVERAGE = {  # sample data: what a full audit reports about its own coverage
    "score_complete": False, "pages_checked": 142,
    "crawl": {"pages_crawled": 150, "html_pages": 142, "discovered": 150, "finished": True, "stopped_because": None},
    "lighthouse": {"performance": 58, "seo": 92, "accessibility": 86, "best_practices": 96,
                   "source_label": "Google PageSpeed Insights (Lighthouse, mobile)"},
    "coverage": {"percent": 93, "complete": False, "areas": [
        {"key": "pages", "label": "Pages crawled", "status": "measured", "detail": "All 142 pages found by following links and the sitemap.", "how_to_enable": ""},
        {"key": "speed", "label": "Speed and Core Web Vitals", "status": "measured", "detail": "PageSpeed Insights: Lighthouse scores.", "how_to_enable": ""},
        {"key": "authority", "label": "Authority (backlinks, domain age)", "status": "partial",
         "detail": "Backlinks only; domain age lookup failed.", "how_to_enable": ""}]},
}


YOU_FINDINGS = [
    {"rule": "ECOM-02", "severity": "critical", "category": "Ecommerce", "title": "Product prices aren't readable by Google",
     "detail": "3 of 8 product pages we checked have no price in their structured data, so Google can't show your price or stock in results.",
     "fix_shopify": "Online Store > Themes > Customize: switch on 'Show product schema', or install a free schema app such as JSON-LD for SEO."},
    {"rule": "CON-01", "severity": "warning", "category": "Content", "title": "Home page title is too short",
     "detail": "Your title is 'Lumen Hollow' (12 characters). It doesn't say what you sell, and that's the words shoppers search for.",
     "fix_shopify": "Online Store > Preferences > Homepage title: 'Hand-poured Soy Candles & Wax Melts | Lumen Hollow'."},
    {"rule": "IMG-01", "severity": "warning", "category": "Images", "title": "14 product images have no description (alt text)",
     "detail": "Google Images can't tell what these pictures show, and screen readers skip them.",
     "fix_shopify": "Products > open a product > click each image > Add alt text, e.g. 'Lavender soy candle in amber jar'."},
    {"rule": "TEC-03", "severity": "warning", "category": "Technical", "title": "Your home page is slow on phones",
     "detail": "The main image takes 3.4 seconds to appear on a mid-range phone. Google's target is under 2.5 seconds.",
     "fix_shopify": "Compress the hero image to under 200 KB (Shopify's image editor or squoosh.app) and remove unused apps."},
    {"rule": "AI-01", "severity": "tip", "category": "AI readiness", "title": "No FAQ that AI assistants can quote",
     "detail": "ChatGPT and Google AI answers often quote short question-and-answer text. You have none on product or collection pages.",
     "fix_shopify": "Add 4-6 FAQs (burn time, wax type, scent strength) to your best-selling collection page."},
    {"rule": "SOC-01", "severity": "tip", "category": "Social", "title": "No share image for social media",
     "detail": "Links to your shop on Facebook or WhatsApp show no picture.",
     "fix_shopify": "Online Store > Preferences > Social sharing image: upload a 1200x628 photo."},
]

SAMPLE = {
    "sample": True,
    "data_mode": "demo",
    "url": "https://lumenhollow.co.uk",
    "domain": "lumenhollow.co.uk",
    "search_data": True,
    "notes": [],
    "niche": {"label": "Hand-poured soy candles", "category": "Home fragrance", "audience": "Gift buyers and home decor fans, mostly women 25-45",
              "price_band": "Mid-range (£18-£32)", "keywords": ["soy candles", "scented candles uk", "candle gift set"]},
    "you": {
        "domain": "lumenhollow.co.uk", "url": "https://lumenhollow.co.uk",
        "traffic": 2600, "keywords": 610, "top3": 14, "top10": 72,
        "backlinks": {"referring_domains": 134, "backlinks": 780, "domain_rank": 27},
        "ai_visibility": {"mentions": 2, "prompts_total": 24, "share_pct": 8},
        "site": _site("Lumen Hollow", "Hand-poured soy candles made in Devon. Free UK delivery over £40.", "Candles made slowly", 142, 12, 24, 48, priced=5),
        "seo_audit": _audit(64, {"Indexability": 92, "Content": 58, "Images": 47, "Links": 75, "Ecommerce": 51, "Social": 60, "Technical": 63, "AI readiness": 40}, YOU_FINDINGS) | {"aeo": YOU_AEO, "site_kind": "shop", "platform": "shopify", **YOU_COVERAGE},
        "top_keywords": [{"keyword": "devon candles", "rank": 2, "volume": 320}, {"keyword": "soy wax melts", "rank": 7, "volume": 2900}],
    },
    "competitors": [
        {
            "domain": "fernwickcandles.co.uk", "url": "https://fernwickcandles.co.uk", "relevance": 92, "found_by": ["search", "serp"],
            "traffic": 12400, "keywords": 2210, "top3": 146, "top10": 520, "shared_keywords": 188,
            "why_competitor": "Ranks for 188 of the same searches as you, including 'soy candles uk' and 'candle gift set'.",
            "backlinks": {"referring_domains": 310, "backlinks": 4200, "domain_rank": 41},
            "ai_visibility": {"mentions": 11, "prompts_total": 24, "share_pct": 41},
            "price_position": {"label": "pricier", "diff_pct": 18},
            "strengths": ["Detailed scent notes and burn times on every product", "Gift sets from £35 with free gift wrap", "Featured in two national gift guides"],
            "weaknesses": ["Delivery costs £4.95 under £60", "Slow site on phones", "Only 3 reviews per product on average"],
            "site": _site("Fernwick Candles | Luxury Soy Candles & Gift Sets UK", "Luxury hand-poured soy candles and gift sets, made in the Cotswolds.", "Luxury soy candles", 128, 16, 28, 65),
            "seo_audit": _audit(78, {"Indexability": 95, "Content": 84, "Images": 70, "Links": 80, "Ecommerce": 88, "Social": 75, "Technical": 58, "AI readiness": 72}, [
                {"rule": "TEC-03", "severity": "warning", "category": "Technical", "title": "Slow on phones", "detail": "", "fix": ""}]) | {"aeo": _aeo(81, [100, 70, 75, 80, 60])},
        },
        {
            "domain": "saltmarshandsage.co.uk", "url": "https://saltmarshandsage.co.uk", "relevance": 84, "found_by": ["search"],
            "traffic": 5300, "keywords": 980, "top3": 41, "top10": 190, "shared_keywords": 121,
            "why_competitor": "Sells similar coastal-scented soy candles at similar prices and ranks for 121 of your searches.",
            "backlinks": {"referring_domains": 120, "backlinks": 900, "domain_rank": 29},
            "ai_visibility": {"mentions": 6, "prompts_total": 24, "share_pct": 22},
            "price_position": {"label": "similar", "diff_pct": -4},
            "strengths": ["Strong blog: 40 posts on candle care and scent pairing", "Subscription box at £22/month"],
            "weaknesses": ["Small range (31 products)", "No reviews shown on product pages"],
            "site": _site("Saltmarsh & Sage – Coastal Soy Candles", "Coastal-inspired soy candles and wax melts, poured by hand in Norfolk.", "Bring the coast home", 31, 10, 23, 40),
            "seo_audit": _audit(71, {"Indexability": 90, "Content": 80, "Images": 62, "Links": 70, "Ecommerce": 66, "Social": 70, "Technical": 72, "AI readiness": 61}, []) | {"aeo": _aeo(69, [100, 55, 60, 50, 60])},
        },
        {
            "domain": "theoddwick.co.uk", "url": "https://theoddwick.co.uk", "relevance": 71, "found_by": ["serp"],
            "traffic": 2100, "keywords": 530, "top3": 12, "top10": 61, "shared_keywords": 74,
            "why_competitor": "Shows up next to you on Google for 'wax melts uk' and 'vegan candles'.",
            "backlinks": {"referring_domains": 38, "backlinks": 260, "domain_rank": 16},
            "ai_visibility": {"mentions": 1, "prompts_total": 24, "share_pct": 4},
            "price_position": {"label": "cheaper", "diff_pct": -38},
            "strengths": ["Cheapest wax melts in the group (from £4)", "Bright, playful brand that does well on TikTok"],
            "weaknesses": ["Thin product descriptions (under 40 words)", "No gift sets", "Missing meta descriptions on most pages"],
            "site": _site("The Odd Wick", "", "Weird and wonderful wax", 87, 4, 14, 26, priced=6),
            "seo_audit": _audit(52, {"Indexability": 88, "Content": 41, "Images": 38, "Links": 55, "Ecommerce": 60, "Social": 52, "Technical": 66, "AI readiness": 30}, []) | {"aeo": _aeo(44, [40, 50, 45, 40, 50], blocked=("OAI-SearchBot",))},
        },
    ],
    "keyword_gaps": [
        {"keyword": "candle gift set", "volume": 9900, "your_rank": None, "intent": "buy", "opportunity": 92, "competitors": [{"domain": "fernwickcandles.co.uk", "rank": 4}, {"domain": "saltmarshandsage.co.uk", "rank": 11}]},
        {"keyword": "soy candles uk", "volume": 4400, "your_rank": 24, "intent": "buy", "opportunity": 85, "competitors": [{"domain": "fernwickcandles.co.uk", "rank": 2}, {"domain": "saltmarshandsage.co.uk", "rank": 6}]},
        {"keyword": "vegan candles", "volume": 2400, "your_rank": None, "intent": "buy", "opportunity": 74, "competitors": [{"domain": "theoddwick.co.uk", "rank": 8}]},
        {"keyword": "how long to burn a candle first time", "volume": 1900, "your_rank": None, "intent": "learn", "opportunity": 61, "competitors": [{"domain": "saltmarshandsage.co.uk", "rank": 3}]},
        {"keyword": "candle subscription box", "volume": 1300, "your_rank": None, "intent": "buy", "opportunity": 58, "competitors": [{"domain": "saltmarshandsage.co.uk", "rank": 5}]},
        {"keyword": "personalised candles", "volume": 6600, "your_rank": 41, "intent": "buy", "opportunity": 55, "competitors": [{"domain": "fernwickcandles.co.uk", "rank": 9}]},
    ],
    "ai_visibility": {
        "engines": ["chatgpt", "gemini", "google_ai_overview"],
        "share": [
            {"domain": "fernwickcandles.co.uk", "mentions": 11, "share_pct": 41},
            {"domain": "saltmarshandsage.co.uk", "mentions": 6, "share_pct": 22},
            {"domain": "lumenhollow.co.uk", "mentions": 2, "share_pct": 8},
            {"domain": "theoddwick.co.uk", "mentions": 1, "share_pct": 4},
        ],
        "prompts": [
            {"prompt": "Best soy candle brands in the UK", "results": {
                "chatgpt": {"mentioned": ["fernwickcandles.co.uk", "saltmarshandsage.co.uk"]},
                "gemini": {"mentioned": ["fernwickcandles.co.uk"]},
                "google_ai_overview": {"mentioned": ["fernwickcandles.co.uk", "lumenhollow.co.uk"]}}},
            {"prompt": "Candle gift set for mum under £40", "results": {
                "chatgpt": {"mentioned": ["fernwickcandles.co.uk"]},
                "gemini": {"mentioned": []},
                "google_ai_overview": {"mentioned": ["saltmarshandsage.co.uk"]}}},
        ],
        "often_named_elsewhere": [{"brand": "Neom", "answers": 5}, {"brand": "Jo Malone", "answers": 4}],
        "often_cited_elsewhere": [{"domain": "goodhousekeeping.com", "answers": 4}, {"domain": "reddit.com", "answers": 3}],
        "advice": [
            {"title": "Get into the articles AI quotes", "detail": "AI answers to your buyers' questions lean on goodhousekeeping.com (4 answers). Contact the writers of those round-ups with a product sample and a one-line reason you belong in them.", "why": "Sample data."},
            {"title": "Answer your buyers' questions on your own pages", "detail": "You weren't named for: \"Candle gift set for mum under £40\". Write a short guide that answers it directly in the first two sentences.", "why": "Sample data."},
        ],
    },
    "price_matches": [
        {"your_product": "Lavender & Cedar Candle 200g", "your_price": 24, "competitor": "fernwickcandles.co.uk", "their_product": "Lavender Fields Candle 220g", "their_price": 28, "currency": "GBP", "diff_pct": -14},
        {"your_product": "Sea Salt Wax Melts (6)", "your_price": 7.5, "competitor": "theoddwick.co.uk", "their_product": "Ocean Melts x6", "their_price": 4.5, "currency": "GBP", "diff_pct": 67},
        {"your_product": "Fig Candle 300g", "your_price": 30, "competitor": "saltmarshandsage.co.uk", "their_product": "Wild Fig Candle 300g", "their_price": 29, "currency": "GBP", "diff_pct": 3},
    ],
    "evidence": [
        {"id": "E1", "text": "fernwickcandles.co.uk ranks #4 for 'candle gift set' (9,900 searches a month). You don't rank in the top 100.", "source": "Google UK rankings, DataForSEO"},
        {"id": "E2", "text": "3 of 8 of your product pages have no price in structured data.", "source": "Our page check"},
        {"id": "E3", "text": "Fernwick charges £4.95 delivery under £60; you offer free delivery over £40.", "source": "fernwickcandles.co.uk/pages/delivery"},
        {"id": "E4", "text": "AI assistants named Fernwick in 11 of 24 shopper questions and you in 2.", "source": "Our AI answers check"},
        {"id": "E5", "text": "The Odd Wick's wax melts are 40% cheaper than yours.", "source": "Product pages"},
    ],
    "advice": {
        "headline": "You're 3rd of 4 against your closest competitors. Fernwick gets about 5x your Google traffic, mostly from gift searches you don't target yet.",
        "site_summary": "Lumen Hollow sells hand-poured soy candles and wax melts from Devon, at mid-range prices (£12-£48), to gift buyers and home decor fans.",
        "improvements": [
            {"title": "Build a 'Candle gift sets' collection page", "impact": "high", "effort": "medium", "evidence": ["E1"],
             "why": "'Candle gift set' gets 9,900 searches a month and Fernwick takes most of them. You sell sets but have no page Google can rank for it.",
             "how": "Products > Collections > Create. Title it 'Candle Gift Sets', add your 3 bundles plus 2 new ones, and write 150 words on who they're for."},
            {"title": "Show your prices and stock in Google", "impact": "high", "effort": "quick", "evidence": ["E2"],
             "why": "Pages without price data lose the price and 'In stock' badge in Google results, which cuts clicks.",
             "how": "Turn on product schema in your theme settings, or install a free JSON-LD app. Takes 10 minutes."},
            {"title": "Put 'soy candles' in your home page title", "impact": "high", "effort": "quick",
             "why": "Your title is just your brand name. Fernwick and Saltmarsh both lead with what they sell and outrank you for 'soy candles uk'.",
             "how": "Online Store > Preferences > Homepage title: 'Hand-poured Soy Candles & Wax Melts | Lumen Hollow'."},
            {"title": "Get listed in 5 UK gift guides", "impact": "medium", "effort": "big",
             "why": "Fernwick has 7x more sites linking to it. Gift guides are where most of those links come from.",
             "how": "Email editors of 'best candles UK' round-ups in October with a sample and a 10% reader code."},
        ],
        "win_their_customers": [
            {"competitor": "fernwickcandles.co.uk", "evidence": ["E3", "E4"],
             "tactic": "Lead with free delivery over £40 in ads and on your gift pages. Fernwick charges £4.95 below £60, which hurts them on the £35-£55 gift orders you both target."},
            {"competitor": "fernwickcandles.co.uk",
             "tactic": "Bid on 'Fernwick candles alternative' and 'luxury candle gift set' on Google Ads with a 'Free UK delivery' headline."},
            {"competitor": "saltmarshandsage.co.uk",
             "tactic": "They have no reviews on product pages. Add a reviews app and ask your last 100 customers for one; social proof wins the shoppers comparing you both."},
            {"competitor": "theoddwick.co.uk", "evidence": ["E5"],
             "tactic": "Don't race them on price. Sell melts in bigger 12-packs at a lower price per melt, and push gift-ready packaging they don't offer."},
        ],
    },
}


# Made-up rankings for the sample shop's own pages, which feed its "best opportunities" list.
SAMPLE_RANKS = {
    "devon candles": {"rank": 2, "volume": 320, "intent": "commercial", "url": "https://lumenhollow.co.uk/"},
    "soy wax melts": {"rank": 7, "volume": 2900, "intent": "transactional", "url": "https://lumenhollow.co.uk/collections/wax-melts"},
    "beeswax candles": {"rank": 14, "volume": 1600, "intent": "transactional", "url": "https://lumenhollow.co.uk/collections/beeswax"},
    "soy candles uk": {"rank": 24, "volume": 4400, "intent": "transactional", "url": "https://lumenhollow.co.uk/collections/soy-candles"},
    "lumen hollow": {"rank": 1, "volume": 90, "intent": "navigational", "url": "https://lumenhollow.co.uk/"},
}


def sample_report() -> dict:
    import copy

    from app.intel import opportunities

    data = copy.deepcopy(SAMPLE)
    gaps = [g for g in data["keyword_gaps"] if not g.get("your_rank")]
    vocab = {w for k in list(SAMPLE_RANKS) + [g["keyword"] for g in gaps] for w in opportunities.words(k)}
    data["you"]["ranks"] = {k: {"rank": v["rank"], "volume": v["volume"]} for k, v in SAMPLE_RANKS.items()}
    data["opportunities"] = opportunities.build(domain="lumenhollow.co.uk", my_rankings=SAMPLE_RANKS, gaps=gaps,
                                                own_brands={"lumen", "hollow"}, site=data["you"]["site"], vocab=vocab)
    return data
