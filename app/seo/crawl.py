"""Full-site crawl: follow internal links from the home page (then sitemap-only addresses), like Screaming Frog,
Semrush and Ahrefs do, within a page cap and a time limit.

What it adds over the sample audit:
- every crawled page runs through all the page rules, so an issue on page 140 is found, not just on the 5 samples;
- the link graph: click depth, pages with one incoming link, orphan pages (in the sitemap, linked from nowhere);
- broken pages, server errors, redirect chains, loops and temporary redirects anywhere on the site;
- sitemap hygiene: listed addresses that redirect, error, are noindexed or point their canonical elsewhere;
- exact and near-duplicate pages, and pages that compete for the same search (keyword cannibalisation);
- hreflang return links.

Honesty rules: a page the site refused (rate limit, bot protection) is "not crawled", never "broken". Orphan
pages are only reported when the crawl finished, because with a cap we can't know a page is linked from nowhere.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from collections import deque
from dataclasses import dataclass, field
from urllib.parse import urldefrag, urlparse, urlunparse

import httpx

from app import config
from app.seo import rules
from app.seo.facts import PageFacts, extract, has_filter_params

log = logging.getLogger(__name__)

SKIP_PARTS = ("/cart", "/account", "/checkout", "/password", "/apps/", "/cdn/", "/cdn-cgi/", "/wp-admin", "/wp-login",
              "/wp-json", "/search", "/login", "/logout", "/signin", "/sign-in", "/register")
NOT_HTML = re.compile(r"\.(pdf|jpe?g|png|gif|webp|avif|svg|ico|xml|zip|gz|mp4|mp3|mov|webm|css|js|json|txt|woff2?|ttf|eot|docx?|xlsx?|pptx?)$", re.I)
TRACKING = re.compile(r"^(utm_\w+|fbclid|gclid|mc_cid|mc_eid|ref|_pos|_sid|_ss|_psq|_fid|variant)$", re.I)
STOP = set("a an and the of for to in on with by at from or your our you my is are be it this that how what why best free "
           "online uk us usa guide guides tips page home official vs near me new top".split())
# Pages about comparing, explaining or advising answer a different kind of search from a landing page
INFORMATIONAL = set("vs versus compare comparison difference differences how what why when guide guides tips tip review reviews "
                    "explained meaning examples example mistakes".split())
# A landing page for a search names what's on offer
OFFER_WORDS = set("practice mock test tests exam exams sample quiz quizzes course courses class classes lessons prep preparation "
                  "online buy price prices pricing shop store sale hire booking service services".split())
# Words that change the wording of a search but not what it's about (prices, formats, years, months)
MODIFIERS = set("practice mock sample test tests exam exams quiz quizzes online free cheap buy best top review reviews "
                "alternative alternatives official compare comparison computer based paper full latest updated sale shop "
                "store uk us 2023 2024 2025 2026 2027 january february march april may june july august september october "
                "november december".split())


def default_max_pages() -> int:
    return int(config.env("SEO_CRAWL_MAX_PAGES", "500"))


@dataclass
class Node:
    url: str
    depth: int | None = None            # clicks from the home page; None = never linked (sitemap only)
    status: int | None = None
    final_url: str | None = None
    hops: list[tuple[str, int]] = field(default_factory=list)  # redirect chain: (url, status)
    loop: bool = False
    inlinks: set[str] = field(default_factory=set)
    in_sitemap: bool = False
    facts: PageFacts | None = None
    refused: bool = False
    content_type: str = ""
    robots_blocked: bool = False


@dataclass
class CrawlResult:
    nodes: dict[str, Node]
    max_pages: int
    finished: bool                       # every discovered page was crawled (no cap, no time-out, no refusals)
    stopped_because: str | None
    seconds: float
    discovered: int
    sitemap_urls: int

    @property
    def pages(self) -> list[Node]:
        return [n for n in self.nodes.values() if n.facts is not None]

    def summary(self) -> dict:
        crawled = [n for n in self.nodes.values() if n.status is not None]
        return {
            "pages_crawled": len(crawled),
            "html_pages": len(self.pages),
            "discovered": self.discovered,
            "sitemap_urls": self.sitemap_urls,
            "max_pages": self.max_pages,
            "finished": self.finished,
            "stopped_because": self.stopped_because,
            "refused": sum(1 for n in self.nodes.values() if n.refused),
            "seconds": round(self.seconds),
            "max_depth": max((n.depth for n in crawled if n.depth is not None), default=0),
        }


def normalise(url: str) -> str:
    url, _ = urldefrag(url)
    p = urlparse(url)
    q = "&".join(x for x in p.query.split("&") if x and not TRACKING.match(x.split("=", 1)[0]))
    return urlunparse((p.scheme, p.netloc.lower(), p.path or "/", "", q, ""))


def crawlable(url: str, host: str) -> bool:
    p = urlparse(url)
    if p.scheme not in ("http", "https") or p.netloc.lower().removeprefix("www.") != host.removeprefix("www."):
        return False
    low = p.path.lower()
    return not (any(s in low for s in SKIP_PARTS) or NOT_HTML.search(low) or has_filter_params(url))


def crawl(site, *, max_pages: int | None = None, seconds: float = 900, known: dict[str, PageFacts] | None = None,
          bot: str = "Googlebot") -> CrawlResult:
    """Breadth-first crawl of `site` (an app.seo.audit.Site). `known` holds pages already fetched (no second request)."""
    max_pages = max_pages or default_max_pages()
    start = time.monotonic()
    host = urlparse(site.base).netloc.lower()
    home = normalise(site.base + "/")
    nodes: dict[str, Node] = {home: Node(home, depth=0)}
    queue: deque[str] = deque([home])
    known = {normalise(k): v for k, v in (known or {}).items()}
    sitemap = [normalise(u) for u in site.sitemap if crawlable(normalise(u), host)]
    for u in sitemap:
        nodes.setdefault(u, Node(u)).in_sitemap = True
    fetched = 0
    stopped = None
    sitemap_phase = False
    while True:
        if not queue and not sitemap_phase:
            sitemap_phase = True  # links exhausted: check sitemap-only addresses (orphan candidates)
            queue.extend(u for u in sitemap if nodes[u].status is None)
        if not queue:
            break
        if fetched >= max_pages:
            stopped = f"reached the {max_pages}-page limit"
            break
        if time.monotonic() - start > seconds:
            stopped = f"reached the {round(seconds / 60)}-minute time limit"
            break
        if site.refused >= 8:
            stopped = "the site started refusing our crawler (rate limit)"
            break
        url = queue.popleft()
        node = nodes[url]
        if node.status is not None:
            continue
        if not site.robots.can_fetch(bot, url) and url != home:
            node.robots_blocked = True
            node.status = 0
            continue
        fetched += 1
        _visit(site, node, known.get(url))
        if node.facts is None:
            continue
        page = node
        target = normalise(node.final_url or url)
        if target != url:
            # A redirect: the page lives at `target`. Count it once there, never once per address that redirects to it.
            dest = nodes.get(target)
            if dest is not None and dest.facts is not None:
                node.facts = None  # already crawled (and its links followed)
                continue
            if dest is None:
                dest = nodes[target] = Node(target)
            dest.status, dest.final_url, dest.facts, dest.content_type = 200, node.final_url, node.facts, node.content_type
            if node.depth is not None and (dest.depth is None or node.depth < dest.depth):
                dest.depth = node.depth
            dest.inlinks |= node.inlinks
            node.facts = None
            page = dest
        noindex_links = "nofollow" in page.facts.meta_robots
        targets = [l["href"] for l in page.facts.internal_links] + [h for _l, h in page.facts.hreflangs]
        for raw in targets:
            href = normalise(raw)
            if not crawlable(href, host):
                continue
            child = nodes.get(href)
            if child is None:
                child = nodes[href] = Node(href)
            child.inlinks.add(page.url)
            if child.depth is None and page.depth is not None and not noindex_links:
                child.depth = page.depth + 1
                if child.status is None:
                    queue.append(href)
    pending = sum(1 for n in nodes.values() if n.status is None)
    refused = any(n.refused for n in nodes.values())
    finished = stopped is None and pending == 0 and not refused
    if stopped is None and refused:
        stopped = "some pages were refused by the site (rate limit or bot protection)"
    return CrawlResult(nodes=nodes, max_pages=max_pages, finished=finished, stopped_because=stopped,
                       seconds=time.monotonic() - start, discovered=len(nodes), sitemap_urls=len(sitemap))


def _visit(site, node: Node, known: PageFacts | None) -> None:
    if known is not None and known.status not in rules.UNCHECKED_STATUSES:
        node.status, node.final_url, node.facts = known.status, known.final_url, known
        # the sample fetch may have started from another address (http, or www/non-www before the audit rebased);
        # only count its redirects if this address really is the one that redirected
        node.hops = [] if normalise(known.final_url or node.url) == node.url else [("", 301)] * max(1, known.redirect_hops)
        return
    try:
        resp = site.get(node.url)
    except httpx.TooManyRedirects:
        node.status, node.loop = 310, True
        return
    except httpx.HTTPError:
        node.status, node.refused = 599, True
        return
    node.status = resp.status_code
    node.final_url = str(resp.url)
    node.hops = [(str(h.url), h.status_code) for h in resp.history]
    node.content_type = resp.headers.get("content-type", "")
    if resp.status_code in rules.UNCHECKED_STATUSES:
        node.refused = True
        return
    if resp.status_code == 200 and "html" in node.content_type:
        f = extract(node.url, node.final_url, 200, resp.text, dict(resp.headers))
        f.redirect_hops = len(resp.history)
        try:
            f.response_ms = int(resp.elapsed.total_seconds() * 1000)
        except RuntimeError:
            pass
        f.main_text = f.main_text[:20000]
        node.facts = f


# ---------------- judging the crawl ----------------

def _shingles(text: str, n: int = 5) -> set[int]:
    words = re.findall(r"\w+", text.lower())
    return {hash(" ".join(words[i:i + n])) for i in range(max(0, len(words) - n + 1))}


def _indexable(n: Node) -> bool:
    f = n.facts
    if f is None or n.status != 200 or "noindex" in f.meta_robots or "noindex" in f.x_robots_tag:
        return False
    if f.canonicals and normalise(f.canonicals[0]).rstrip("/") != normalise(f.final_url).rstrip("/"):
        return False
    return True


def _topic(n: Node, brand: str) -> tuple[str, ...]:
    """What a page is about once modifiers are removed: 'ielts-mock-test-december-2026' -> ('ielts',)."""
    slug = urlparse(n.final_url or n.url).path.rstrip("/").rsplit("/", 1)[-1].lower()
    if re.fullmatch(r"(page-?|part-?|test-?|set-?|no-?)?\d+", slug):
        return ()  # /reading/1, /reading/2 ... are separate items in a numbered series, not rival pages
    words = [w for w in re.split(r"[-_\s]+", slug) if w and not w.isdigit()]
    if not words and n.facts and n.facts.title:
        words = re.findall(r"[a-z0-9]+", n.facts.title.lower().replace(brand, ""))
    if INFORMATIONAL & set(words) or not OFFER_WORDS & set(words):
        return ()  # articles and comparisons don't compete with the landing page for the same search
    core = tuple(sorted({w for w in words if w not in STOP and w not in MODIFIERS and len(w) > 1}))
    return core


_LANG_DIR = re.compile(r"^[a-z]{2,3}(?:[-_][a-z0-9]{2,4})?$", re.I)


def _language(n: Node) -> str:
    """The page's language: a /fr/ or /en-gb/ path prefix if there is one, else the <html lang> value."""
    first = urlparse(n.final_url or n.url).path.strip("/").split("/", 1)[0]
    lang = (n.facts.lang if n.facts else None) or ""
    codes = [l.lower() for l, _h in (n.facts.hreflangs if n.facts else [])] + [lang.lower()]
    if first and _LANG_DIR.match(first) and any(c == first.lower() or c.startswith(first.lower() + "-") for c in codes):
        return first.lower()
    return lang.split("-", 1)[0].lower()


def _ex(urls, k=3) -> str:
    urls = list(urls)
    return ", ".join(urls[:k]) + (f" and {len(urls) - k} more" if len(urls) > k else "")


def findings(result: CrawlResult, brand: str = "") -> list[rules.Finding]:
    F = rules.Finding
    out: list[F] = []
    nodes = list(result.nodes.values())
    crawled = [n for n in nodes if n.status is not None and not n.refused and not n.robots_blocked]

    errors = [n for n in crawled if n.status and n.status >= 400 and n.status not in rules.UNCHECKED_STATUSES and n.status != 310]
    if errors:
        linked = [n for n in errors if n.inlinks]
        out.append(F("CRL-02", WARNING if len(errors) < 5 else CRITICAL, f"{len(errors)} page{'s' if len(errors) > 1 else ''} on your site return{'' if len(errors) > 1 else 's'} an error",
                     "Found while crawling: " + _ex(f"{n.url} ({n.status})" for n in errors) +
                     (f". {len(linked)} {'of them are' if len(errors) > 1 else 'is'} linked from your own pages, e.g. from {sorted(linked[0].inlinks)[0]}." if linked else "."),
                     "Restore these pages, or 301-redirect them to the closest live page and update the links."))
    server = [n for n in nodes if n.status in (500, 502, 504)]
    if server:
        out.append(F("CRL-02", WARNING, f"{len(server)} page{'s' if len(server) > 1 else ''} gave server errors",
                     "These answered 5xx during the crawl (they may be intermittent): " + _ex(n.url for n in server),
                     "Check your server or app logs for these addresses."))

    loops = [n for n in crawled if n.loop]
    chains = [n for n in crawled if len(n.hops) > 1 and not n.loop]
    if loops or chains:
        detail = []
        if loops:
            detail.append("redirect loops (never reach a page): " + _ex(n.url for n in loops))
        if chains:
            detail.append("chains of 2+ redirects: " + _ex(f"{n.url} ({len(n.hops)} hops)" for n in chains))
        out.append(F("CRL-03", CRITICAL if loops else WARNING, "Redirect loops or chains on your site", "; ".join(detail) + ".",
                     "Point every redirect, and every link, straight at the final address."))
    temp = [n for n in crawled if n.hops and any(code in (302, 307) for _u, code in n.hops) and n.inlinks]
    if temp:
        out.append(F("CRL-03", TIP, f"{len(temp)} linked address{'es' if len(temp) > 1 else ''} use{'' if len(temp) > 1 else 's'} a temporary redirect (302/307)",
                     "Temporary redirects tell Google to keep the old address: " + _ex(n.url for n in temp),
                     "Use 301 redirects for permanent moves."))

    ok_pages = [n for n in crawled if n.status == 200 and n.facts is not None]
    if result.finished:
        orphans = [n for n in ok_pages if n.in_sitemap and not n.inlinks and n.depth != 0]
        if orphans:
            out.append(F("CRL-04", WARNING, f"{len(orphans)} orphan page{'s' if len(orphans) > 1 else ''} (in your sitemap, linked from nowhere)",
                         "No page on your site links to " + _ex(n.url for n in orphans) +
                         ". Google finds and values pages mainly through links; orphans rank poorly.",
                         "Link to each from a relevant menu, hub or related page, or drop it from the sitemap if it's not needed."))
    deep = [n for n in ok_pages if n.depth is not None and n.depth > 3 and _indexable(n)]
    if deep:
        out.append(F("CRL-05", TIP if len(deep) < 10 else WARNING, f"{len(deep)} page{'s' if len(deep) > 1 else ''} need{'' if len(deep) > 1 else 's'} more than 3 clicks from the home page",
                     "Deep pages get crawled less and pass less value: " + _ex(f"{n.url} ({n.depth} clicks)" for n in deep),
                     "Link to important pages from the home page, menus or hub pages."))
    single = [n for n in ok_pages if len(n.inlinks) == 1 and n.depth not in (0, None) and _indexable(n)]
    if single and len(ok_pages) >= 10:
        out.append(F("CRL-06", TIP, f"{len(single)} page{'s' if len(single) > 1 else ''} with only one internal link pointing in",
                     "Pages linked from one place look unimportant to Google: " + _ex(n.url for n in single),
                     "Add links from related pages and hubs."))

    sm_bad = {"redirect": [], "error": [], "noindex": [], "canonical": []}
    for n in crawled:
        if not n.in_sitemap:
            continue
        if n.hops:
            sm_bad["redirect"].append(n.url)
        elif n.status and n.status >= 400:
            sm_bad["error"].append(n.url)
        elif n.facts and ("noindex" in n.facts.meta_robots or "noindex" in n.facts.x_robots_tag):
            sm_bad["noindex"].append(n.url)
        elif n.facts and n.facts.canonicals and normalise(n.facts.canonicals[0]).rstrip("/") != normalise(n.facts.final_url).rstrip("/"):
            sm_bad["canonical"].append(n.url)
    labels = {"redirect": "redirect", "error": "return errors", "noindex": "are set to noindex", "canonical": "point their canonical elsewhere"}
    parts = [f"{len(v)} {labels[k]} (e.g. {v[0]})" for k, v in sm_bad.items() if v]
    if parts:
        out.append(F("CRL-07", WARNING, "Sitemap lists pages Google shouldn't index",
                     "Your sitemap should only list live, indexable, canonical pages. Of the listed pages we crawled: " + "; ".join(parts) + ".",
                     "Remove those addresses from the sitemap (most platforms do this automatically once the page is fixed).",
                     "Shopify builds the sitemap itself: unpublish or delete the product/page, or remove the noindex."))
    blocked = [n for n in nodes if n.robots_blocked and n.inlinks]
    if blocked:
        out.append(F("CRL-08", TIP, f"{len(blocked)} linked page{'s' if len(blocked) > 1 else ''} blocked by robots.txt",
                     "Your own pages link to addresses Google isn't allowed to crawl: " + _ex(n.url for n in blocked),
                     "If these should rank, remove the Disallow rule; if not, consider removing the links."))

    idx = [n for n in ok_pages if _indexable(n)]
    by_hash: dict[str, list[Node]] = {}
    for n in idx:
        text = re.sub(r"\s+", " ", n.facts.main_text.lower()).strip()
        if len(text.split()) >= 30:
            by_hash.setdefault(hashlib.sha1(text.encode()).hexdigest(), []).append(n)
    exact = [g for g in by_hash.values() if len(g) > 1]
    if exact:
        out.append(F("CRL-09", WARNING, f"{sum(len(g) for g in exact)} pages are exact duplicates",
                     "Same text, different address, no canonical between them: " + "; ".join(_ex((n.url for n in g), 2) for g in exact[:3]) +
                     ". Google picks one and may pick the wrong one.",
                     "Merge them, or set a canonical from the copies to the main page."))
    near = []
    sh = [(n, _shingles(n.facts.main_text)) for n in idx if n.facts.word_count >= 150]
    exact_ids = {id(n) for g in exact for n in g}
    for i in range(len(sh)):
        for j in range(i + 1, len(sh)):
            a, b = sh[i], sh[j]
            if id(a[0]) in exact_ids and id(b[0]) in exact_ids or not a[1] or not b[1]:
                continue
            jac = len(a[1] & b[1]) / len(a[1] | b[1])
            if jac >= 0.85:
                near.append((a[0].url, b[0].url, jac))
    if near:
        out.append(F("CRL-10", WARNING, f"{len(near)} pair{'s' if len(near) > 1 else ''} of near-duplicate pages",
                     "These pages share at least 85% of their text: " + "; ".join(f"{a} and {b} ({j:.0%})" for a, b, j in near[:3]) + ".",
                     "Make each page clearly different, or merge them and redirect the spare."))

    groups: dict[tuple, list[Node]] = {}
    for n in idx:
        if n.depth == 0:
            continue
        t = _topic(n, brand.lower())
        if t:
            # translations of a page answer searches in another language: they don't compete with each other
            groups.setdefault((_language(n),) + t, []).append(n)
    canni = [(t, g) for t, g in groups.items() if len(g) >= 2]
    canni.sort(key=lambda x: -len(x[1]))
    if canni:
        t, g = canni[0]
        more = f" Also: {'; '.join(' '.join(x[1:]) + f' ({len(y)} pages)' for x, y in canni[1:4])}." if len(canni) > 1 else ""
        out.append(F("CRL-11", WARNING, f"{len(g)} pages compete for the same search ('{' '.join(t[1:])}')",
                     "Their addresses and titles target the same topic with different wording: " + _ex((n.url for n in g), 7) +
                     ". Google usually ranks one page per site for a search, so they split each other's chances (keyword "
                     "cannibalisation)." + more + " Confirm in Search Console > Performance > Queries > Pages.",
                     "Pick one main page per search. Merge or redirect the others into it, or re-focus each on a distinct search "
                     "and link them to the main page."))

    # hreflang: every alternate should link back (return links), and point at live pages
    by_url = {normalise(n.final_url or n.url): n for n in ok_pages}
    missing_return, broken_alt = [], []
    for n in ok_pages:
        me = normalise(n.final_url or n.url)
        for lang, href in n.facts.hreflangs:
            target = by_url.get(normalise(href))
            if normalise(href) == me:
                continue
            if target is None:
                t = result.nodes.get(normalise(href))
                if t is not None and t.status and t.status >= 300:
                    broken_alt.append(f"{href} ({t.status})")
                continue
            if not any(normalise(h) == me for _l, h in target.facts.hreflangs):
                missing_return.append(f"{n.url} -> {href}")
    if missing_return or broken_alt:
        out.append(F("CRL-12", WARNING, "hreflang links aren't reciprocal",
                     "Google ignores hreflang pairs that don't link back to each other or that point at redirects/errors. " +
                     "; ".join(filter(None, ["No return link: " + _ex(missing_return, 2) if missing_return else "",
                                             "Not a live page: " + _ex(broken_alt, 2) if broken_alt else ""])),
                     "Each language version must list every other version (and itself) with hreflang."))
    return out


CRITICAL, WARNING, TIP = rules.CRITICAL, rules.WARNING, rules.TIP


# ---------------- page resources and outbound links ----------------

def _size_by_range(site, url: str) -> str | None:
    try:
        r = site._raw("GET", url, follow_redirects=True, headers={"Range": "bytes=0-0"})
    except httpx.HTTPError:
        return None
    total = (r.headers.get("content-range") or "").rsplit("/", 1)[-1]
    if r.status_code == 206 and total.isdigit():
        return total
    length = r.headers.get("content-length")
    return length if r.status_code == 200 and length and length.isdigit() else None


def check_resources(site, pages: list[PageFacts], budget: int = 80, external_budget: int = 40) -> dict:
    """HEAD the images, scripts and stylesheets the pages use (most-used first), plus a sample of outbound links.
    Records broken files, large images (by Content-Length), files with no cache lifetime, and dead outbound links.
    Refusals (403/429/5xx) are counted as unchecked, never as broken."""
    host = urlparse(site.base).netloc.lower()
    uses: dict[str, tuple[str, set]] = {}
    for f in pages:
        for kind, urls in (("image", [i["src"] for i in f.images if i.get("src")]), ("script", f.scripts), ("stylesheet", f.stylesheets)):
            for u in urls:
                u = u if u.startswith("http") else None if u.startswith("data:") else _abs(f.final_url, u)
                if u:
                    uses.setdefault(u, (kind, set()))[1].add(f.final_url)
    ordered = sorted(uses.items(), key=lambda kv: -len(kv[1][1]))[:budget]
    out = {"checked": 0, "unchecked": 0, "broken": [], "large_images": [], "uncached": [], "external_checked": 0, "external_broken": []}
    for url, (kind, on_pages) in ordered:
        try:
            r = site._raw("HEAD", url, follow_redirects=True)
            if r.status_code in (403, 405, 501):
                r = site._raw("GET", url, follow_redirects=True, headers={"Range": "bytes=0-0"})
        except httpx.HTTPError:
            out["unchecked"] += 1
            continue
        if r.status_code in rules.UNCHECKED_STATUSES:
            out["unchecked"] += 1
            continue
        out["checked"] += 1
        if r.status_code in (404, 410):
            out["broken"].append({"url": url, "kind": kind, "status": r.status_code, "pages": len(on_pages), "example": sorted(on_pages)[0]})
            continue
        size = r.headers.get("content-length")
        if kind == "image" and r.status_code in (200, 206) and not (size and size.isdigit() and int(size) > 1):
            size = _size_by_range(site, url)  # CDNs often answer HEAD without a length; a 1-byte range gives the total
            if size is None:
                out["image_size_unknown"] = out.get("image_size_unknown", 0) + 1
        if kind == "image" and size and str(size).isdigit() and int(size) > 300_000:
            out["large_images"].append({"url": url, "kb": int(size) // 1024, "pages": len(on_pages)})
        cc = (r.headers.get("cache-control") or "").lower()
        if kind != "image" and r.status_code == 200 and urlparse(url).netloc.lower() == host and (
                not cc or "no-store" in cc or "no-cache" in cc or "max-age=0" in cc) and not r.headers.get("expires"):
            out["uncached"].append(url)
    external: dict[str, str] = {}
    if config.env("SEO_OUTSIDE_CHECKS", "1") == "0":
        pages = []  # tests: no requests to other sites
    for f in pages:
        for link in f.external_links:
            href = link["href"].split("#")[0]
            if urlparse(href).netloc and href not in external:
                external[href] = f.final_url
    with httpx.Client(timeout=10, follow_redirects=True, headers={"User-Agent": config.USER_AGENT}) as client:
        for href, src in list(external.items())[:external_budget]:
            try:
                r = client.head(href)
                if r.status_code in (403, 405, 501):
                    r = client.get(href)
            except httpx.ConnectError:
                out["external_checked"] += 1
                out["external_broken"].append({"url": href, "status": "site doesn't exist", "on": src})
                continue
            except httpx.HTTPError:
                continue
            if r.status_code in rules.UNCHECKED_STATUSES:
                continue
            out["external_checked"] += 1
            if r.status_code in (404, 410):
                out["external_broken"].append({"url": href, "status": r.status_code, "on": src})
    return out


def _abs(base: str, u: str) -> str | None:
    from urllib.parse import urljoin
    try:
        return urljoin(base, u)
    except ValueError:
        return None


def resource_findings(res: dict) -> list[rules.Finding]:
    F = rules.Finding
    out = []
    if res.get("broken"):
        b = res["broken"]
        out.append(F("CRL-13", WARNING, f"{len(b)} broken image{'s' if len(b) > 1 else ''} or file{'s' if len(b) > 1 else ''}",
                     "These images, scripts or stylesheets return 404, so parts of your pages are missing: " +
                     "; ".join(f"{x['url']} ({x['kind']}, on {x['pages']} page{'s' if x['pages'] > 1 else ''})" for x in b[:3]) + ".",
                     "Re-upload the files or remove the references (often an old theme asset or an uninstalled app)."))
    if res.get("large_images"):
        big = sorted(res["large_images"], key=lambda x: -x["kb"])
        out.append(F("IMG-07", TIP, f"{len(big)} large image file{'s' if len(big) > 1 else ''} (over 300 KB)",
                     "Large images slow pages, especially on phones: " + "; ".join(f"{x['url']} ({x['kb']} KB)" for x in big[:3]) + ".",
                     "Resize to the largest size shown and compress, or serve WebP/AVIF.",
                     "Shopify serves resized WebP automatically when the theme uses image_url with a width; re-upload huge originals smaller."))
    if res.get("uncached"):
        out.append(F("TEC-22", TIP, f"{len(res['uncached'])} script or style file{'s' if len(res['uncached']) > 1 else ''} without a cache lifetime",
                     "Returning visitors download them again on every page: " + _ex(res["uncached"], 2) + ".",
                     "Send Cache-Control: public, max-age=31536000 for versioned static files."))
    if res.get("external_broken"):
        eb = res["external_broken"]
        out.append(F("LNK-09", TIP, f"{len(eb)} broken outbound link{'s' if len(eb) > 1 else ''}",
                     "Links to other sites that no longer exist: " + "; ".join(f"{x['url']} ({x['status']}, on {x['on']})" for x in eb[:3]) + ".",
                     "Update or remove them; dead outbound links make content look neglected."))
    return out
