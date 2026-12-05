"""Page-level checks added in the Dec 2026 benchmark (see docs/seo-audit-benchmark.md).

They close the gaps against Semrush Site Audit, Ahrefs Site Audit, Screaming Frog, Sitebulb, Lighthouse,
SEOptimer and Seobility: document basics, compression, server speed, security headers, accessibility,
structured-data validation, URL hygiene, link hygiene, and everything Lighthouse itself reports.

Registered into app.seo.rules.RULES on import (rules.py imports this module at the end).
Site-wide checks that need a crawl or other hosts (orphans, depth, duplicates, TLS, DNS, domain age,
backlinks) live in app/seo/crawl.py and app/seo/site_checks.py.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from app.seo.facts import PageFacts
from app.seo.rules import CRITICAL, F, INFO, TIP, WARNING, rule  # noqa: F401

RANK = {"home", "product", "collection"}


def _ok(f: PageFacts) -> bool:
    return f.status == 200


# ---------------- Technical: document basics ----------------

@rule("TEC-09")
def doctype(f: PageFacts):
    if _ok(f) and not f.has_doctype:
        return F("TEC-09", TIP, "No <!DOCTYPE html> declaration",
                 "Without it browsers render the page in 'quirks mode', which can break layout on some devices.",
                 "Add <!DOCTYPE html> as the very first line of the page.")
    return []


@rule("TEC-10")
def charset(f: PageFacts):
    if _ok(f) and not f.charset_declared:
        return F("TEC-10", WARNING, "Character encoding isn't declared",
                 "Without a charset, accented letters, £ signs and emoji can show as garbage for some visitors and crawlers.",
                 "Add <meta charset=\"utf-8\"> near the top of <head>, or send Content-Type: text/html; charset=utf-8.")
    return []


@rule("TEC-11")
def meta_refresh(f: PageFacts):
    if _ok(f) and f.meta_refresh is not None:
        return F("TEC-11", WARNING, "Page uses a meta refresh",
                 f"<meta http-equiv=\"refresh\" content=\"{f.meta_refresh[:60]}\"> moves visitors on after a delay. Google "
                 "treats it as a weak redirect and it confuses screen readers.",
                 "Use a server-side 301 redirect instead.")
    return []


@rule("TEC-12")
def frames_plugins(f: PageFacts):
    if not _ok(f):
        return []
    out = []
    if f.frames:
        out += F("TEC-12", WARNING, "Page is built with frames",
                 "Content inside <frame> or <frameset> isn't indexed as part of this page.", "Rebuild the page without frames.")
    if f.plugins:
        out += F("TEC-12", WARNING, f"{f.plugins} plugin element{'s' if f.plugins > 1 else ''} (<object>/<embed>)",
                 "Flash and similar plugins no longer run in any browser, and search engines can't read them.",
                 "Replace them with HTML5 video, images or text.")
    return out


@rule("TEC-13")
def deprecated(f: PageFacts):
    if _ok(f) and f.deprecated_tags:
        return F("TEC-13", TIP, "Outdated HTML tags", "Found: " + ", ".join(f"<{t}>" for t in f.deprecated_tags) +
                 ". They are obsolete in HTML5 and may display differently across browsers.", "Replace them with CSS.")
    return []


@rule("TEC-14")
def text_ratio(f: PageFacts):
    if _ok(f) and f.html_bytes > 20_000 and f.text_ratio < 0.08 and (f.page_type in RANK or f.key_page or f.is_article):
        return F("TEC-14", TIP, f"Low text-to-code ratio ({f.text_ratio:.0%})",
                 f"Only {f.text_ratio:.0%} of the page's {f.html_bytes // 1024} KB is readable text; the rest is code. "
                 "Heavy code slows crawling and loading.",
                 "Move inline scripts and styles into cached files and remove unused app code.",
                 "Uninstalled Shopify apps often leave snippets in theme.liquid; remove them.")
    return []


@rule("TEC-15")
def compression(f: PageFacts):
    if _ok(f) and f.headers and f.html_bytes > 5_000 and not f.headers.get("content-encoding"):
        return F("TEC-15", WARNING, "Page isn't compressed",
                 f"The {f.html_bytes // 1024} KB HTML was sent without gzip or Brotli, so it downloads up to 5x slower.",
                 "Turn on gzip or Brotli compression on your server or CDN (Cloudflare does it by default).")
    return []


@rule("TEC-16")
def server_speed(f: PageFacts):
    ms = f.response_ms
    if not _ok(f) or ms is None:
        return []
    if ms > 1800:
        return F("TEC-16", WARNING, f"Server is slow to respond ({ms / 1000:.1f}s)",
                 f"Our crawler waited {ms / 1000:.1f}s for this page's HTML (Google suggests under 0.8s to first byte). "
                 "Slow servers get crawled less and lose visitors before anything shows.",
                 "Add page caching or a CDN, and check for slow plugins or database queries.")
    if ms > 800:
        return F("TEC-16", TIP, f"Server response could be faster ({ms / 1000:.1f}s)",
                 f"Our crawler waited {ms / 1000:.1f}s for the HTML. Under 0.8s is good.",
                 "Page caching or a CDN usually brings this down.")
    return []


@rule("TEC-17")
def render_blocking(f: PageFacts):
    n = f.blocking_head_resources
    total = len(f.scripts) + len(f.stylesheets)
    if not _ok(f):
        return []
    out = []
    if n >= 4:
        out += F("TEC-17", TIP, f"{n} render-blocking files in <head>",
                 "Scripts without async/defer and stylesheets in the head must download before anything shows.",
                 "Add defer to scripts, inline the critical CSS and load the rest later.",
                 "Remove apps you don't use; each app's script usually loads in theme.liquid's head.")
    if total > 40:
        out += F("TEC-17", TIP, f"{total} separate JavaScript and CSS files",
                 "Each file is another request. Semrush and Sitebulb flag pages over about 30–40.",
                 "Combine files and remove scripts from apps or widgets you no longer use.")
    return out


@rule("TEC-18")
def viewport_width(f: PageFacts):
    if _ok(f) and f.viewport and "width=" not in f.viewport_content:
        return F("TEC-18", WARNING, "Viewport tag has no width",
                 "The viewport tag is there but doesn't set width=device-width, so phones may still show a zoomed-out page.",
                 "Use <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">.")
    return []


@rule("TEC-19")
def analytics(f: PageFacts):
    if _ok(f) and f.page_type == "home" and not f.analytics:
        return F("TEC-19", TIP, "No analytics found",
                 "We couldn't see Google Analytics, Tag Manager or another analytics tool, so you can't measure what SEO brings in. "
                 "(Tools loaded only after cookie consent can be missed.)",
                 "Add Google Analytics 4 (free) or a privacy-friendly tool such as Plausible.",
                 "Shopify: Online Store > Preferences > Google Analytics, or the Google & YouTube app.")
    return []


@rule("TEC-20")
def duplicate_meta(f: PageFacts):
    if not _ok(f):
        return []
    out = []
    if f.title_count > 1:
        out += F("TEC-20", WARNING, f"{f.title_count} <title> tags", "Google uses one; which one is unpredictable.",
                 "Keep a single <title> in the head.")
    if f.meta_description_count > 1:
        out += F("TEC-20", WARNING, f"{f.meta_description_count} meta descriptions", "Google picks one, or ignores both.",
                 "Keep a single meta description; an SEO app and the theme are often both adding one.")
    return out


# ---------------- Lighthouse (whatever Google's own tool reports) ----------------

def _lh(f: PageFacts) -> dict:
    return f.lighthouse or {}


@rule("SPD-01")
def lighthouse_performance(f: PageFacts):
    lh = _lh(f)
    perf = lh.get("performance")
    if perf is None:
        return []
    src = lh.get("source_label") or "Lighthouse (mobile)"
    if perf < 50:
        return F("SPD-01", WARNING, f"Mobile speed score is poor ({perf}/100)",
                 f"{src} scored this page {perf}/100 for performance. " + _lab_numbers(lh),
                 "Start with the biggest savings listed under 'Speed savings'.")
    if perf < 90:
        return F("SPD-01", TIP, f"Mobile speed score could be better ({perf}/100)",
                 f"{src} scored this page {perf}/100 (90+ is good). " + _lab_numbers(lh),
                 "See the 'Speed savings' finding for what to fix first.")
    return []


def _lab_numbers(lh: dict) -> str:
    parts = []
    for key, label, unit in (("fcp_ms", "First paint", "s"), ("lcp_lab_ms", "Largest paint", "s"), ("tbt_ms", "Blocking time", "ms"),
                             ("si_ms", "Speed index", "s")):
        v = lh.get(key)
        if v is not None:
            parts.append(f"{label} {v / 1000:.1f}s" if unit == "s" else f"{label} {v:.0f}ms")
    return ("Lab numbers: " + ", ".join(parts) + ".") if parts else ""


@rule("SPD-02")
def lighthouse_savings(f: PageFacts):
    opps = _lh(f).get("opportunities") or []
    if not opps:
        return []
    top = ", ".join(f"{o['title']} (~{o['savings_ms'] / 1000:.1f}s)" if o.get("savings_ms") else o["title"] for o in opps[:5])
    return F("SPD-02", TIP, f"Speed savings: {len(opps)} improvement{'s' if len(opps) > 1 else ''} found",
             f"Lighthouse estimates these would speed the page up: {top}.",
             "Fix the biggest saving first. Most come from images, unused JavaScript and render-blocking files.")


@rule("SPD-03")
def lighthouse_failed(f: PageFacts):
    """Every Lighthouse SEO, accessibility and best-practice audit that failed, so nothing Google's tool sees is missed."""
    lh = _lh(f)
    out = []
    for cat, rid_title in (("seo", "Lighthouse SEO checks failed"), ("accessibility", "Lighthouse accessibility checks failed"),
                           ("best-practices", "Lighthouse best-practice checks failed")):
        failed = (lh.get("failed") or {}).get(cat) or []
        if failed:
            score = lh.get(cat.replace("-", "_"))
            sev = WARNING if cat == "seo" or (score is not None and score < 70) else TIP
            out += F("SPD-03", sev, f"{rid_title} ({score}/100)" if score is not None else rid_title,
                     "Google's Lighthouse flagged: " + "; ".join(a["title"] for a in failed[:8]) + ".",
                     "Open PageSpeed Insights for this page to see each item and the elements involved.")
    return out


# ---------------- Security ----------------

@rule("SEC-01")
def security_headers(f: PageFacts):
    if not _ok(f) or f.page_type != "home" or not f.headers:
        return []
    h = f.headers
    missing = []
    https = f.final_url.startswith("https://")
    if https and "strict-transport-security" not in h:
        missing.append("Strict-Transport-Security (HSTS)")
    if "x-content-type-options" not in h:
        missing.append("X-Content-Type-Options")
    if "x-frame-options" not in h and "frame-ancestors" not in h.get("content-security-policy", ""):
        missing.append("X-Frame-Options or CSP frame-ancestors")
    if "referrer-policy" not in h:
        missing.append("Referrer-Policy")
    if not missing:
        return []
    sev = WARNING if https and missing[0].startswith("Strict") else TIP
    return F("SEC-01", sev, f"{len(missing)} security header{'s' if len(missing) > 1 else ''} missing",
             "Missing: " + ", ".join(missing) + ". These protect visitors from downgrade, clickjacking and sniffing attacks "
             "and are part of Lighthouse's and Sitebulb's checks.",
             "Add them at your server or CDN (Cloudflare: SSL/TLS > Edge Certificates > HSTS; Transform Rules for the rest).")


@rule("SEC-02")
def version_leak(f: PageFacts):
    if not _ok(f) or f.page_type != "home":
        return []
    leaks = [f"{k}: {v}" for k, v in f.headers.items() if k in ("server", "x-powered-by") and re.search(r"\d+\.\d+", v or "")]
    if leaks:
        return F("SEC-02", TIP, "Server software version is public",
                 "Headers reveal " + "; ".join(leaks)[:120] + ", which tells attackers which known holes to try.",
                 "Hide version numbers in your server settings (e.g. server_tokens off; expose_php = Off).")
    return []


@rule("SEC-03")
def email_privacy(f: PageFacts):
    if _ok(f) and f.inline_emails and f.page_type in ("home", "other"):
        return F("SEC-03", TIP, "E-mail address shown as plain text",
                 f"{f.inline_emails[0]} is readable by spam bots that harvest addresses.",
                 "Use a contact form, or a mailto: link with the address lightly obfuscated.")
    return []


# ---------------- Links ----------------

@rule("LNK-06")
def internal_nofollow(f: PageFacts):
    if _ok(f) and f.internal_nofollow:
        return F("LNK-06", WARNING, f"{f.internal_nofollow} internal link{'s' if f.internal_nofollow > 1 else ''} marked nofollow",
                 "nofollow on links to your own pages stops them passing value and can stop Google crawling them.",
                 "Remove rel=\"nofollow\" from links to your own pages (keep it for login, cart and filter links if you like).")
    return []


@rule("LNK-07")
def http_internal(f: PageFacts):
    if _ok(f) and f.http_internal_links:
        n = len(f.http_internal_links)
        return F("LNK-07", WARNING, f"{n} link{'s' if n > 1 else ''} to the http:// version of your site",
                 f"Each one makes visitors and Google take an extra redirect, or reach an insecure page. First: {f.http_internal_links[0]}",
                 "Change the links to https://.")
    return []


@rule("LNK-08")
def too_many_links(f: PageFacts):
    if _ok(f) and f.link_count > 1000:
        return F("LNK-08", TIP, f"{f.link_count} links on one page",
                 "Huge numbers of links dilute the value each one passes and slow the page.",
                 "Trim mega-menus and footers; link to fewer, more relevant pages.")
    return []


# ---------------- URL hygiene ----------------

@rule("CRL-01")
def url_hygiene(f: PageFacts):
    if not _ok(f):
        return []
    p = urlparse(f.final_url)
    path = p.path
    problems = []
    if "_" in path:
        problems.append("underscores (Google treats words joined by _ as one word; use hyphens)")
    if path != path.lower():
        problems.append("capital letters (URLs are case-sensitive, so /Page and /page are different pages)")
    if "%20" in path or " " in path:
        problems.append("spaces")
    if len(f.final_url) > 115:
        problems.append(f"length ({len(f.final_url)} characters; keep under about 100)")
    if len(parse_qs(p.query)) > 2:
        problems.append(f"{len(parse_qs(p.query))} query parameters")
    if problems:
        return F("CRL-01", TIP, "Address could be cleaner", "This page's URL has " + "; ".join(problems) + ".",
                 "Use short, lower-case, hyphenated addresses. If you change one, 301-redirect the old address.")
    return []


# ---------------- Content extras ----------------

@rule("CNT-12")
def h1_equals_title(f: PageFacts):
    if _ok(f) and f.title and f.h1s and f.h1s[0].strip().lower() == f.title.strip().lower() and f.page_type != "product":
        return F("CNT-12", TIP, "H1 is word-for-word the same as the title",
                 "Using the title and H1 for two wordings of the topic covers more of the phrases people search for.",
                 "Keep the title search-focused (with your brand) and make the H1 a natural headline.")
    return []


@rule("SOC-04")
def og_url(f: PageFacts):
    og = f.og.get("og:url")
    if _ok(f) and og and f.canonicals:
        a, b = urlparse(og), urlparse(f.canonicals[0])
        if (a.netloc.lower().removeprefix("www."), a.path.rstrip("/")) != (b.netloc.lower().removeprefix("www."), b.path.rstrip("/")):
            return F("SOC-04", TIP, "og:url doesn't match the canonical",
                     f"Shares are credited to {og}, but the canonical is {f.canonicals[0]}.", "Make og:url the same as the canonical address.")
    return []


# ---------------- Structured data ----------------

@rule("SCH-01")
def schema_errors(f: PageFacts):
    errs = [x for x in f.schema_issues if x["level"] == "error"]
    if _ok(f) and errs:
        return F("SCH-01", WARNING, f"{len(errs)} structured-data error{'s' if len(errs) > 1 else ''}",
                 "Google can't show rich results (review stars, prices, breadcrumbs) for items with errors: " +
                 "; ".join(x["message"] for x in errs[:4]),
                 "Fix the listed properties, then re-test the page in Google's Rich Results Test.",
                 "Theme or app JSON-LD is usually in snippets/ or the app's settings; product fields come from the product editor.")
    return []


@rule("SCH-02")
def schema_recommended(f: PageFacts):
    warns = [x for x in f.schema_issues if x["level"] == "warning"]
    if _ok(f) and warns and (f.page_type in RANK or f.key_page or f.is_article):
        return F("SCH-02", TIP, f"Structured data could be fuller ({len(warns)} recommended field{'s' if len(warns) > 1 else ''} missing)",
                 "; ".join(x["message"] for x in warns[:5]), "Add the recommended properties to make richer results possible.")
    return []


@rule("SCH-03")
def local_business(f: PageFacts):
    local = any(t in ("LocalBusiness",) or t.endswith(("Store", "Business", "Service", "Restaurant")) for t in f.json_ld_types)
    # An address already given in Organization data is enough for an online business; LocalBusiness only matters
    # for a place customers visit, so only suggest it when the address appears nowhere in structured data.
    in_data = any(isinstance(it, dict) and it.get("address") for it in f.json_ld_items)
    if _ok(f) and f.page_type == "home" and f.site_kind == "site" and f.has_address and not local and not in_data:
        return F("SCH-03", TIP, "Address shown but not in your structured data",
                 "You show a postal address on the page, but no Organization or LocalBusiness data carries it.",
                 "If customers visit you there, add LocalBusiness JSON-LD (name, address, telephone, opening hours). "
                 "If you work online, add the address to your Organization data instead.")
    return []


# ---------------- Accessibility & mobile ----------------

@rule("ACC-01")
def unlabeled_inputs(f: PageFacts):
    if _ok(f) and f.inputs_without_label:
        n = f.inputs_without_label
        return F("ACC-01", WARNING, f"{n} form field{'s' if n > 1 else ''} without a label",
                 "Screen-reader users can't tell what to type, and it fails WCAG 1.3.1 / 4.1.2.",
                 "Give each field a <label for=...> or an aria-label.")
    return []


@rule("ACC-02")
def unnamed_buttons_links(f: PageFacts):
    if not _ok(f):
        return []
    out = []
    if f.buttons_without_name:
        out += F("ACC-02", WARNING, f"{f.buttons_without_name} button{'s' if f.buttons_without_name > 1 else ''} with no name",
                 "Icon-only buttons with no text or aria-label are announced as just 'button'.",
                 "Add visible text or an aria-label (e.g. aria-label=\"Open menu\").")
    if f.links_without_name:
        out += F("ACC-02", WARNING, f"{f.links_without_name} link{'s' if f.links_without_name > 1 else ''} with no text",
                 "Links with no text (often icon or image links without alt) tell Google and screen readers nothing about the target.",
                 "Add link text, an aria-label, or alt text on the image inside the link.")
    return out


@rule("ACC-03")
def iframe_titles(f: PageFacts):
    if _ok(f) and f.iframes_without_title:
        return F("ACC-03", TIP, f"{f.iframes_without_title} embedded frame{'s' if f.iframes_without_title > 1 else ''} without a title",
                 "Screen readers announce untitled iframes (maps, videos) with no description.", "Add title=\"...\" to each <iframe>.")
    return []


@rule("ACC-04")
def zoom(f: PageFacts):
    if _ok(f) and f.zoom_disabled:
        return F("ACC-04", WARNING, "Zooming is disabled on phones",
                 "The viewport tag blocks pinch-zoom (user-scalable=no or maximum-scale below 2), which fails WCAG 1.4.4.",
                 "Remove user-scalable=no and maximum-scale from the viewport tag.")
    return []


@rule("ACC-05")
def markup_a11y(f: PageFacts):
    if not _ok(f):
        return []
    parts = []
    if f.duplicate_ids:
        parts.append(f"{len(f.duplicate_ids)} duplicate id{'s' if len(f.duplicate_ids) > 1 else ''} ({', '.join(f.duplicate_ids[:3])})")
    if f.positive_tabindex:
        parts.append(f"{f.positive_tabindex} element{'s' if f.positive_tabindex > 1 else ''} with tabindex above 0")
    if parts:
        return F("ACC-05", TIP, "Markup that confuses keyboard and screen-reader users", "Found " + " and ".join(parts) + ".",
                 "Make ids unique and use tabindex=\"0\" or \"-1\" only.")
    return []
