"""Full-site crawl, site-wide checks, Lighthouse parsing, structured-data validation and the coverage-aware score."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import config
from app.seo import audit, crawl, schema, scoring, site_checks, vitals

LONG = " ".join(f"word{i}" for i in range(220))


def page(title, body, extra_head="", canonical=None):
    can = f'<link rel="canonical" href="{canonical}">' if canonical else ""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{title}</title>'
            f'<meta name="description" content="{title} description that is long enough to be useful for searchers.">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">{can}{extra_head}</head>'
            f"<body><main><h1>{title}</h1>{body}</main></body></html>")


class FakeSite:
    """A small brochure site with planted problems a full crawl should find."""

    def __init__(self):
        self.pages = {}
        site = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path = self.path
                if path in site.redirects:
                    self.send_response(site.redirects[path][1])
                    self.send_header("Location", site.redirects[path][0])
                    self.end_headers()
                    return
                body = site.pages.get(path)
                if body is None:
                    if site.soft404:
                        body = page("Oops", "<p>Sorry</p>")
                    else:
                        self.send_response(404)
                        self.end_headers()
                        return
                ctype = "application/xml" if path.endswith(".xml") else "text/plain" if path.endswith(".txt") else "text/html; charset=utf-8"
                data = body.encode() if isinstance(body, str) else body
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg" if path.endswith(".jpg") else "text/javascript" if path.endswith(".js") else ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if self.command == "GET":
                    self.wfile.write(data)

            do_HEAD = do_GET

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.redirects = {}
        self.soft404 = False
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


@pytest.fixture
def fake():
    s = FakeSite()
    u = s.url
    nav = ('<a href="/ielts-practice-test">IELTS practice test</a><a href="/ielts-mock-test">IELTS mock test</a>'
           '<a href="/ielts-online-test">IELTS online test</a><a href="/about">About</a><a href="/old-page">Old</a>'
           '<a href="/moved">Moved</a><a href="/level1">Guides</a><a href="/copy-a">A</a><a href="/copy-b">B</a>')
    s.pages = {
        "/": page("Mock Test Room", f"<p>{LONG}</p>{nav}<img src='/missing.png' alt='gone' width='9' height='9'>"
                       "<img src='/big.jpg' alt='big' width='9' height='9'><script src='/app.js' defer></script>"),
        "/big.jpg": b"x" * 400_000,
        "/app.js": "console.log(1)",
        "/ielts-practice-test": page("IELTS Practice Test Online", f"<p>Practice {LONG}</p><a href='/'>Home</a>"),
        "/ielts-mock-test": page("IELTS Mock Test", f"<p>Mock {LONG} extra</p><a href='/'>Home</a>"),
        "/ielts-online-test": page("IELTS Online Test Free", f"<p>Online {LONG} more</p><a href='/'>Home</a>"),
        "/about": page("About us", "<p>We help students prepare.</p><a href='/'>Home</a>",
                       extra_head='<link rel="alternate" hreflang="fr" href="/fr/about">'),
        "/fr/about": page("A propos", "<p>Nous aidons.</p>"),
        "/final": page("Final page", "<p>Where the redirects end.</p><a href='/'>Home</a>"),
        "/level1": page("Level 1", "<a href='/level2'>Next</a>"),
        "/level2": page("Level 2", "<a href='/level3'>Next</a>"),
        "/level3": page("Level 3", "<a href='/level4'>Next</a>"),
        "/level4": page("Level 4", f"<p>{LONG}</p>"),
        "/copy-a": page("Copy A", "<p>" + "the same words again and again " * 20 + "</p>").replace("<h1>Copy A", "<h1>Copy"),
        "/copy-b": page("Copy B", "<p>" + "the same words again and again " * 20 + "</p>").replace("<h1>Copy B", "<h1>Copy"),
        "/orphan": page("Orphan page", "<p>Nobody links here.</p>"),
        "/hidden": page("Hidden", "<p>noindex</p>", extra_head='<meta name="robots" content="noindex">'),
        "/robots.txt": "User-agent: *\nDisallow: /private\nNoindex: /x\n",
        "/sitemap.xml": ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' +
                         "".join(f"<url><loc>{u}{p}</loc></url>" for p in ("/", "/about", "/orphan", "/hidden", "/moved")) + "</urlset>"),
    }
    s.redirects = {"/moved": ("/moved-again", 302), "/moved-again": ("/final", 301)}
    yield s
    s.close()


def run(site, **kw):
    config.CRAWL_DELAY_SECONDS = 0
    return audit.audit_site(site.url, with_vitals=False, delay=0, crawl=True, **kw)


def test_full_crawl_finds_site_wide_problems(fake):
    out = run(fake)
    rules_found = {x["rule"] for x in out["findings"]}
    by_rule = {}
    for x in out["findings"]:
        by_rule.setdefault(x["rule"], []).append(x)
    assert out["crawl"]["finished"] is True and out["crawl"]["html_pages"] >= 14
    assert {"CRL-02", "CRL-03", "CRL-04", "CRL-05", "CRL-07", "CRL-09", "CRL-11", "CRL-12", "IDX-17", "LNK-01"} <= rules_found
    assert "/orphan" in by_rule["CRL-04"][0]["detail"]
    assert "ielts" in by_rule["CRL-11"][0]["title"] and "3 pages" in by_rule["CRL-11"][0]["title"]
    assert "/level4" in by_rule["CRL-05"][0]["detail"]
    assert "/missing.png" in by_rule["CRL-13"][0]["detail"] and "/big.jpg" in by_rule["IMG-07"][0]["detail"]
    assert "/app.js" in by_rule["TEC-22"][0]["detail"]
    assert any("noindex" in x["detail"] and "redirect" in x["detail"] for x in by_rule["CRL-07"])
    assert any("temporary" in x["title"] for x in by_rule["CRL-03"])
    # page rules ran on crawled pages beyond the sample, and counts are aggregated across pages
    assert out["pages_checked"] >= 14
    assert all("pages_affected" in x for x in out["findings"])
    # nothing about speed or backlinks was measured, so the coverage says so and the score isn't "complete"
    cov = {a["key"]: a for a in out["coverage"]["areas"]}
    assert cov["pages"]["status"] == "measured" and cov["speed"]["status"] == "not_measured"
    assert out["score_complete"] is False and "Speed" not in out["category_scores"]


def test_orphans_not_claimed_when_crawl_is_capped(fake):
    out = run(fake, max_crawl_pages=3)
    assert out["crawl"]["finished"] is False and "3-page limit" in out["crawl"]["stopped_because"]
    assert "CRL-04" not in {x["rule"] for x in out["findings"]}
    assert {a["key"]: a["status"] for a in out["coverage"]["areas"]}["pages"] == "partial"


def test_soft_404_and_robots_errors(fake):
    fake.soft404 = True
    out = run(fake, max_crawl_pages=2)
    rules_found = {x["rule"] for x in out["findings"]}
    assert "IDX-16" in rules_found and "IDX-17" in rules_found


def test_robots_problems_and_registrable():
    assert site_checks.robots_problems("Disallow: /a\nUser-agent: *\nFoo: bar\nnonsense") == [
        "line 1: disallow before any User-agent line (ignored by Google)", "line 3: unknown directive 'foo'",
        "line 4: 'nonsense' isn't a directive"]
    assert site_checks.registrable("www.teamsupply.uk") == "teamsupply.uk"
    assert site_checks.registrable("shop.acme.co.uk") == "acme.co.uk"
    assert site_checks.registrable("mocktestroom.com") == "mocktestroom.com"


def test_site_check_findings():
    f = {r.rule for r in site_checks.findings({
        "tls": {"valid": True, "days_left": 5, "protocol": "TLSv1.3", "http2": False},
        "www": {"other": "https://www.x.com/", "status": 200, "redirects": False}, "soft404_status": 200,
        "robots_problems": [], "sitemap_in_robots": False, "sitemap": {"errors": [], "http_urls": 3, "too_big": []},
        "email_dns": {"spf": True, "dmarc": False}, "domain_age": {"registered": "2026-06-01", "months": 6}})}
    assert f == {"SEC-04", "TEC-21", "IDX-15", "IDX-16", "IDX-17", "IDX-18", "SEC-06", "OFF-01"}
    assert site_checks.findings({"tls": {"valid": True, "days_left": 80, "protocol": "TLSv1.3", "http2": True},
                                 "domain_age": {"registered": "2015-01-01", "months": 140}}) == []


def test_authority_findings():
    assert scoring.authority_findings({"referring_domains": 4})[0].severity == "warning"
    assert scoring.authority_findings({"referring_domains": 25})[0].severity == "tip"
    assert "Competitors" in scoring.authority_findings({"referring_domains": 40}, [120, 90, 150])[0].title
    assert scoring.authority_findings({"referring_domains": 400}) == []
    assert scoring.authority_findings(None) == []


def test_backlinks_from_context_measure_authority(fake):
    out = run(fake, max_crawl_pages=2, backlinks={"referring_domains": 3, "backlinks": 9, "domain_rank": 1})
    assert "OFF-02" in {x["rule"] for x in out["findings"]} and "Authority" in out["category_scores"]
    assert {a["key"]: a["status"] for a in out["coverage"]["areas"]}["authority"] == "partial"  # no domain age in tests


def test_score_uses_spread_and_only_measured_categories():
    one = [{"category": "Content", "severity": "warning", "pages_affected": 1}]
    every = [{"category": "Content", "severity": "warning", "pages_affected": 100}]
    m = set(scoring.WEIGHTS) - {"Speed"}
    assert scoring.category_scores(one, 100, m)["Content"] > scoring.category_scores(every, 100, m)["Content"]
    assert scoring.category_scores([], 1, m)["Speed"] is None
    cats = scoring.category_scores(every, 100, m)
    assert scoring.site_score(cats, "site") < 100


def test_aggregate_merges_same_issue_across_pages():
    x = {"rule": "IMG-01", "severity": "warning", "title": "3 images without alt text", "category": "Images"}
    y = {**x, "title": "7 images without alt text"}
    agg = scoring.aggregate([("u1", "other", [x]), ("u2", "other", [y])], [])
    assert len(agg) == 1 and agg[0]["pages_affected"] == 2 and agg[0]["examples"] == ["u1", "u2"]


def test_topic_grouping():
    n = crawl.Node("https://x.com/ielts-mock-test-december-2026", final_url="https://x.com/ielts-mock-test-december-2026")
    assert crawl._topic(n, "") == ("ielts",)
    n2 = crawl.Node("https://x.com/ielts-listening-practice", final_url="https://x.com/ielts-listening-practice")
    assert crawl._topic(n2, "") == ("ielts", "listening")


def test_schema_validation():
    issues = schema.validate([{"@type": "Product", "name": "X", "offers": {"@type": "Offer", "price": "£5"}},
                              {"@type": "FAQPage"}, {"@type": "Course", "name": "IELTS"}])
    msgs = {(i["type"], i["property"], i["level"]) for i in issues}
    assert ("Offer", "priceCurrency or priceSpecification", "error") in msgs
    assert ("Offer", "price", "error") in msgs  # "£5" isn't a number
    assert not any(t in ("FAQPage", "Course") for t, _p, _l in msgs)  # results Google has retired
    assert ("Product", "image", "warning") in msgs


def test_lighthouse_summary_lists_failed_audits_and_savings():
    lh = {"lighthouseVersion": "12.0", "categories": {
        "performance": {"score": 0.62, "auditRefs": [{"id": "render-blocking-resources", "weight": 0}]},
        "seo": {"score": 0.92, "auditRefs": [{"id": "link-text", "weight": 1}, {"id": "document-title", "weight": 1},
                                              {"id": "structured-data", "weight": 0}]},
        "accessibility": {"score": 0.81, "auditRefs": [{"id": "color-contrast", "weight": 7}]},
        "best-practices": {"score": 1.0, "auditRefs": []}},
        "audits": {
            "link-text": {"title": "Links do not have descriptive text", "score": 0, "scoreDisplayMode": "binary"},
            "document-title": {"title": "Document has a title", "score": 1, "scoreDisplayMode": "binary"},
            "structured-data": {"title": "Structured data is valid", "score": None, "scoreDisplayMode": "manual"},
            "color-contrast": {"title": "Low contrast text", "score": 0, "scoreDisplayMode": "binary"},
            "render-blocking-resources": {"title": "Eliminate render-blocking resources", "score": 0.3,
                                          "details": {"type": "opportunity", "overallSavingsMs": 1450}},
            "first-contentful-paint": {"numericValue": 2900}, "total-blocking-time": {"numericValue": 640}}}
    out = vitals.parse({"lighthouseResult": lh})["lighthouse"]
    assert (out["performance"], out["seo"], out["accessibility"], out["best_practices"]) == (62, 92, 81, 100)
    assert out["failed"]["seo"] == [{"id": "link-text", "title": "Links do not have descriptive text"}]
    assert out["failed"]["accessibility"][0]["id"] == "color-contrast"
    assert out["opportunities"][0] == {"id": "render-blocking-resources", "title": "Eliminate render-blocking resources", "savings_ms": 1450}
    assert out["fcp_ms"] == 2900 and out["tbt_ms"] == 640


def test_speed_not_measured_is_reported_not_scored(monkeypatch):
    monkeypatch.setattr(vitals.config, "env", lambda k, d="": "0" if k == "SEO_OUTSIDE_CHECKS" else d)
    data, why = vitals.measure("https://example.com")
    assert data is None and "turned off" in why


def test_report_view_shows_coverage_and_never_calls_old_audits_complete():
    from app import report_view
    new = {"score": 100, "rule_version": "2026.12.4", "findings": [], "score_complete": False, "pages_checked": 40,
           "coverage": {"percent": 78, "complete": False, "areas": [{"key": "speed", "label": "Speed", "status": "not_measured",
                                                                      "detail": "Not measured", "how_to_enable": "Add a key"}]}}
    a = report_view.audit_for({"seo_audit": new})
    assert a["coverage"]["percent"] == 78 and a["complete"] is False and a["pages_checked"] == 40
    old = {"score": 100, "rule_version": "2026.12.3", "findings": []}
    assert report_view.audit_for({"seo_audit": old})["complete"] is False


def test_report_page_renders_coverage():
    from fastapi.testclient import TestClient

    from app.main import app
    with TestClient(app) as client:
        html = client.get("/sample").text
    assert "This score covers 93% of the full audit" in html and "Partly measured" in html
    assert "Google Lighthouse (mobile):" in html and "SEO 92" in html


def test_competing_pages_skip_guides_and_comparisons():
    def topic(slug):
        return crawl._topic(crawl.Node("https://x.com/" + slug, final_url="https://x.com/" + slug), "")
    same = ["ielts-practice-test", "ielts-mock-test", "ielts-online-test", "ielts-sample-test",
            "ielts-computer-based-practice-test", "ielts-mock-test-december-2026", "ielts-official-practice-and-free-alternatives"]
    assert {topic(s) for s in same} == {("ielts",)}
    assert topic("ielts-computer-vs-paper") == () and topic("how-ielts-is-scored") == ()
    assert topic("ielts-listening-practice") == ("ielts", "listening")


def test_www_redirect_is_followed(fake):
    # the site lives on its final host; links to it must be crawled, and the typed host isn't "a second copy"
    out = run(fake, max_crawl_pages=3)
    assert out["url"] == fake.url and out["crawl"]["html_pages"] == 3


def test_svg_titles_are_not_page_titles():
    from app.seo.facts import extract
    html = '<html><head><title>Real</title></head><body><svg><title>icon</title></svg><svg><title>x</title></svg></body></html>'
    assert extract("https://x.com/", "https://x.com/", 200, html, {}).title_count == 1


def test_capped_crawl_counts_toward_coverage_by_share():
    cov = scoring.coverage(kind="site", crawl={"finished": False, "html_pages": 3, "discovered": 459, "stopped_because": "rate limit"},
                           sample_pages=3, refused_pages=0, speed=None, speed_reason="x", lighthouse=False, site_facts=None,
                           backlinks_measured=False, backlinks_reason="x", links_checked="3")
    full = scoring.coverage(kind="site", crawl={"finished": True, "html_pages": 459, "discovered": 459},
                            sample_pages=3, refused_pages=0, speed=None, speed_reason="x", lighthouse=False, site_facts=None,
                            backlinks_measured=False, backlinks_reason="x", links_checked="all")
    assert full["percent"] - cov["percent"] >= 19


def test_www_resolve_reads_the_redirect_target():
    import httpx

    class Stub:
        def __init__(self, status, loc):
            self.r = httpx.Response(status, headers={"location": loc} if loc else {})

        def _raw(self, *a, **k):
            return self.r
    # main host is www; bare name 301s to it: fine
    assert site_checks.www_resolve(Stub(301, "https://www.w.com/"), "https://www.w.com")["redirects"] is True
    # the other name answers 200 itself: a real duplicate
    assert site_checks.www_resolve(Stub(200, None), "https://www.w.com")["redirects"] is False
    # redirect to itself (another path on the other host) doesn't count
    assert site_checks.www_resolve(Stub(301, "/home"), "https://w.com")["redirects"] is False


def test_robots_txt_most_specific_rule_wins_like_google():
    from app.seo.robots import GoogleRobots
    r = GoogleRobots()
    r.parse(["User-agent: *", "Allow: /", "Disallow: /go/", "Disallow: /*.pdf$", "Allow: /go/ok",
             "User-agent: Googlebot-Image", "Disallow: /"])
    assert r.can_fetch("Googlebot", "https://x.com/") and r.can_fetch("Googlebot", "https://x.com/about")
    assert not r.can_fetch("Googlebot", "https://x.com/go/?ul=hi")  # urllib's first-match reading says yes
    assert r.can_fetch("Googlebot", "https://x.com/go/ok")           # longer Allow beats shorter Disallow
    assert not r.can_fetch("Googlebot", "https://x.com/a/file.pdf") and r.can_fetch("Googlebot", "https://x.com/file.pdf?x=1")
    assert not r.can_fetch("Googlebot-Image", "https://x.com/") and r.can_fetch("Googlebot-Image", "https://x.com/robots.txt")
    assert r.can_fetch("CompetitorWatchBot/0.1 (+https://x)", "https://x.com/about")
    tie = GoogleRobots()
    tie.parse(["User-agent: *", "Disallow: /page", "Allow: /page"])
    assert tie.can_fetch("Googlebot", "https://x.com/page")  # Allow wins a tie


def test_crawl_obeys_robots_and_counts_redirected_pages_once(fake):
    fake.pages["/robots.txt"] = "User-agent: *\nAllow: /\nDisallow: /go/\n"
    fake.pages["/"] = fake.pages["/"].replace("</main>", "<a href='/go/?ul=hi'>hi</a><a href='/r1'>r1</a><a href='/r2'>r2</a></main>")
    fake.redirects.update({"/go/?ul=hi": ("/?ul=hi", 302), "/r1": ("/about", 301), "/r2": ("/about", 301)})
    out = run(fake)
    assert out["crawl"]["finished"] is True
    urls = [p["url"] for p in out["pages"]]
    assert not any("/go/" in u or "ul=hi" in u for u in urls)          # blocked by the more specific Disallow
    assert sum(1 for u in urls if u.rstrip("/") == fake.url + "/about") == 1, urls  # three addresses, one page
    titles = [x for x in out["findings"] if x["rule"] == "CNT-03"]
    assert not titles


def test_known_page_reached_after_rebase_is_not_a_redirect():
    from app.seo.facts import extract
    f = extract("https://www.x.com/", "https://www.x.com/", 200, page("Home", "<p>hi</p>"), {})
    f.redirect_hops = 1  # the first fetch started at https://x.com/
    n = crawl.Node("https://www.x.com/")
    crawl._visit(None, n, f)
    assert n.hops == [] and n.facts is f
    moved = crawl.Node("https://www.x.com/old")
    crawl._visit(None, moved, f)
    assert moved.hops  # this address really did redirect


def test_translations_do_not_compete_with_each_other():
    from app.seo.facts import extract

    def node(path, lang, alts):
        head = "".join(f'<link rel="alternate" hreflang="{c}" href="https://x.com{p}">' for c, p in alts)
        html = page("IELTS mock test", f"<p>{LONG} {path}</p>", extra_head=head).replace('lang="en"', f'lang="{lang}"')
        n = crawl.Node("https://x.com" + path, depth=1, status=200, final_url="https://x.com" + path)
        n.facts = extract(n.url, n.url, 200, html, {})
        return n
    alts = [("en", "/ielts-mock-test"), ("hi", "/hi/ielts-mock-test"), ("ur", "/ur/ielts-mock-test")]
    nodes = [node("/ielts-mock-test", "en", alts), node("/hi/ielts-mock-test", "hi", alts), node("/ur/ielts-mock-test", "ur", alts)]
    res = crawl.CrawlResult(nodes={n.url: n for n in nodes}, max_pages=10, finished=True, stopped_because=None, seconds=1,
                            discovered=3, sitemap_urls=0)
    assert not [x for x in crawl.findings(res) if x.rule == "CRL-11"]
    nodes.append(node("/ielts-practice-test", "en", []))
    res.nodes = {n.url: n for n in nodes}
    canni = [x for x in crawl.findings(res) if x.rule == "CRL-11"]
    assert canni and "2 pages" in canni[0].title and "/hi/" not in canni[0].detail


def test_thin_crawl_gets_a_provisional_grade(fake):
    out = run(fake, max_crawl_pages=2)
    assert out["grade"] == "Provisional" and "Based on 2 of" in out["score_basis"]
    full = run(fake)
    assert full["grade"] != "Provisional" and full["score_basis"] is None


def test_local_lighthouse_reports_the_median_run():
    runs = [{"lighthouse": {"performance": p, "source_label": "x"}} for p in (45, 75, 70)]
    pick = vitals.median_run(runs)
    assert pick["lighthouse"]["performance"] == 70 and pick["lighthouse"]["performance_runs"] == [45, 75, 70]
    assert "median of 3" in pick["lighthouse"]["source_label"] and vitals.median_run([]) is None


def test_offers_only_need_prices_where_google_shows_them():
    course = {"@type": "Course", "name": "IELTS mock", "description": "d",
              "offers": {"@type": "Offer", "category": "Partially Free", "url": "https://x.com/pricing"}}
    assert schema.validate([course]) == []  # Course info is retired and its offer has no price result
    product = {"@type": "Product", "name": "Bat", "offers": {"@type": "Offer", "url": "https://x.com/bat"}}
    assert {x["property"] for x in schema.validate([product]) if x["level"] == "error"} >= {"price or priceSpecification"}
    faq = {"@type": "FAQPage", "mainEntity": []}
    assert schema.validate([faq]) == []  # FAQ results stopped showing on 7 May 2026


def test_numbered_series_pages_do_not_compete():
    def topic(path):
        return crawl._topic(crawl.Node("https://x.com" + path, final_url="https://x.com" + path), "")
    assert topic("/ielts-practice-test/listening/1") == () and topic("/ielts-practice-test/reading/4") == ()


def test_product_group_variants_supply_image_and_portrait_social_image():
    from app.seo import rules
    from app.seo.facts import extract
    ld = ('<script type="application/ld+json">{"@type":"ProductGroup","name":"Shirt","brand":{"@type":"Brand","name":"B"},'
          '"productGroupID":"1","hasVariant":[{"@type":"Product","image":"https://x.com/a.jpg","sku":"s1",'
          '"offers":{"@type":"Offer","price":"10","priceCurrency":"GBP"}}]}</script>'
          '<meta property="og:image:width" content="1165"><meta property="og:image:height" content="2051">')
    f = extract("https://x.com/products/shirt", "https://x.com/products/shirt", 200, page("Shirt", "<p>x</p>", extra_head=ld), {})
    f.site_kind, f.page_type = "shop", "product"
    eco = rules.product_fields(f)
    assert eco == [] or "image" not in eco[0].detail
    soc = rules.og_size(f)[0]
    assert "portrait" in soc.title and "cropped" in soc.detail


def test_local_business_not_suggested_when_organization_has_the_address():
    from app.seo import checks
    from app.seo.facts import extract
    ld = ('<script type="application/ld+json">{"@type":"Organization","name":"M","url":"https://x.com",'
          '"address":{"@type":"PostalAddress","streetAddress":"1 High St"}}</script>')
    f = extract("https://x.com/", "https://x.com/", 200, page("Home", "<address>1 High St</address>", extra_head=ld), {})
    f.site_kind, f.page_type = "site", "home"
    assert checks.local_business(f) == []


def test_variants_inherit_from_their_product_group():
    group = {"@type": "ProductGroup", "name": "Hoodie", "description": "d", "brand": "W", "productGroupID": "1", "variesBy": "size",
             "hasVariant": [{"@type": "Product", "sku": "s", "offers": {"@type": "Offer", "price": "£5", "priceCurrency": "GBP"}}]}
    issues = schema.validate([group])
    assert not [i for i in issues if i["type"] == "Product"]
    assert ("Offer", "price", "error") in {(i["type"], i["property"], i["level"]) for i in issues}


def test_half_read_crawl_is_still_provisional(fake):
    out = run(fake, max_crawl_pages=5)
    assert out["crawl"]["html_pages"] < out["crawl"]["discovered"] / 2 and out["grade"] == "Provisional"
