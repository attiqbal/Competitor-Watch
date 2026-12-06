"""Measuring results from AI search, not just auditing for it.

- referrers.py   which visits came from an AI assistant (ChatGPT, Perplexity, Gemini, Copilot, Claude...)
- shopify_ai.py  AI-referred visits (ShopifyQL sessions) and sales (orders' customer journey) for a connected Shopify store
- citations.py   how often your site is cited / named per AI engine, week by week, from the stored AI-answer runs
- google.py      Google Search Console: clicks, impressions and top queries (Google counts AI Overviews and AI Mode here too)
- bing.py        Bing Webmaster Tools: search queries by API key, plus the AI Performance (Copilot citations) CSV export
- store.py       connections (encrypted tokens) and saved snapshots so each number can be compared with last time
- routes.py      the "AI search results" page and its connect / refresh / upload actions
"""
