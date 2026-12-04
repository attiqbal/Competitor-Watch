"""SEO: the audit engine, plus the DataForSEO client.

Audit engine (owned by the SEO-audit work):

    from app.seo import audit_site, audit_page, audit_html

    report = audit_site("https://shop.co.uk")            # home + product + collection, speed data, one score
    report["score"], report["grade"], report["category_scores"], report["top_issues"]

    page = audit_page("https://shop.co.uk/products/x")   # one page, fetched
    page = audit_html(url, html)                         # HTML you already have; no network (extension)

Every finding is a dict:
    {rule, severity (critical|warning|tip|info), category, title, detail, fix, fix_shopify}
Scoring: start at 100; critical -15 (max -45), warning -5 (max -30), tip -1 (max -10).

DataForSEO helpers (competitors, rankings, keyword gaps) stay importable as before:
    from app import seo; seo.find_competitors(domain)
"""

from app.seo.audit import audit_html, audit_page, audit_site, grade  # noqa: F401
from app.seo.dataforseo import (  # noqa: F401
    NOT_COMPETITORS,
    domain_overview,
    enabled,
    find_competitors,
    keyword_changes,
    keyword_gaps,
    ranked_keywords,
)
from app.seo.rules import CATEGORIES, IMPLEMENTED, RULE_VERSION  # noqa: F401
