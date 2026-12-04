"""Answer-engine optimisation (AEO): can ChatGPT, Perplexity, Claude, Copilot and Google's AI answers
reach, understand, trust and quote this site?

This is a readiness checklist with its own 0-100 score. It is not a prediction of how often AI tools
will cite the site; for that the competitor report measures real AI answers (app/intel/visibility.py).

Where the checks come from (all checked December 2026):
- Google, "Optimizing your website for generative AI features on Google Search"
  (developers.google.com/search/docs/fundamentals/ai-optimization-guide): AI search is still SEO; content
  must be crawlable, indexable and snippet-eligible; llms.txt and "chunking" are not needed for Google.
- OpenAI, Anthropic and Perplexity crawler docs: OAI-SearchBot, Claude-SearchBot and PerplexityBot decide
  whether a site can be cited in their search; GPTBot, ClaudeBot, Google-Extended and CCBot are training only.
- AgriciDaniel/claude-seo, skill seo-geo (MIT): separate search bots from training bots; front-load answers,
  question headings, lists and tables, author and dates, entity (sameAs) links; llms.txt carries no weight.
- zubair-trabzada/geo-seo-claude (MIT): passage citability signals (definitions, facts, self-contained text).
- Auriti-Labs/geo-optimizer-skill (MIT): CDN/firewall blocking of AI bots, hidden prompt-injection text,
  about/contact trust pages.
- Aggarwal et al., "GEO: Generative Engine Optimization", KDD 2024 (arXiv 2311.09735): adding statistics,
  quotations and cited sources raised visibility in generative answers in their tests.
No code was copied from these projects; the checks were rewritten for this engine.

Rule IDs: AEO-01..AEO-14. The AEO score also counts the SEO engine's AI-readiness rules that matter here
(AIR-01/02/03/05/09) and TEC-05 (content needs JavaScript), so a site isn't told the same thing twice.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from app.seo.facts import PageFacts
from app.seo.rules import CRITICAL, INFO, TIP, WARNING, Finding

AEO_VERSION = "2026.12.1"

# Crawlers that decide whether an AI search tool can read and cite a page, with what each one powers.
AI_SEARCH_CRAWLERS = {
    "OAI-SearchBot": "ChatGPT search",
    "ChatGPT-User": "ChatGPT opening a link for a user",
    "Claude-SearchBot": "Claude search",
    "Claude-User": "Claude opening a link for a user",
    "PerplexityBot": "Perplexity",
    "Bingbot": "Bing and Microsoft Copilot",
    "Googlebot": "Google Search, AI Overviews and AI Mode",
    "Applebot": "Siri, Spotlight and Safari",
}
# Training-only crawlers: blocking these is a business choice and costs no AI-search visibility.
AI_TRAINING_CRAWLERS = {
    "GPTBot": "OpenAI model training",
    "ClaudeBot": "Anthropic model training",
    "Google-Extended": "Gemini training (not Google Search)",
    "CCBot": "Common Crawl",
    "Applebot-Extended": "Apple Intelligence training",
    "Meta-ExternalAgent": "Meta AI training",
    "Bytespider": "ByteDance training",
}
# User agents for the firewall/CDN check: one request each, and only on the site the user says is theirs
# (audit_site(check_bots=True); the competitor report turns it on for "you" only, never for competitors).
BOT_USER_AGENTS = {
    "OAI-SearchBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; OAI-SearchBot/1.3; +https://openai.com/searchbot",
    "PerplexityBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; PerplexityBot/1.0; +https://perplexity.ai/perplexitybot)",
    "Claude-SearchBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Claude-SearchBot/1.0; +https://www.anthropic.com)",
}

CATEGORIES = {
    "access": ("Can AI tools reach it", 30),
    "answers": ("Easy to quote", 25),
    "trust": ("Trust signals", 20),
    "entity": ("Clear about who you are", 15),
    "facts": ("Facts and sources", 10),
}
# Which category each rule counts towards (including the shared SEO rules).
RULE_CATEGORY = {
    "AIR-01": "access", "AEO-01": "access", "AEO-02": "access", "AIR-09": "access", "TEC-05": "access", "AIR-02": "access",
    "AEO-03": "answers", "AEO-04": "answers", "AEO-05": "answers", "AEO-06": "answers", "AIR-03": "answers",
    "AEO-07": "trust", "AEO-08": "trust", "AEO-09": "trust", "AEO-14": "trust",
    "AIR-05": "entity", "AEO-10": "entity", "AEO-11": "entity",
    "AEO-12": "facts", "AEO-13": "facts", "AIR-04": "access",
}
SHARED_RULES = {"AIR-01", "AIR-02", "AIR-03", "AIR-04", "AIR-05", "AIR-09", "TEC-05"}


def _f(rule_id, severity, title, detail, fix, fix_shopify=""):
    return [Finding(rule_id, severity, title, detail, fix, fix_shopify)]


def _content_page(f: PageFacts) -> bool:
    """A page with enough text that people (and AI tools) would read it for answers."""
    return f.status == 200 and f.word_count >= 250 and f.page_type != "collection"


RULES = []


def rule(fn):
    RULES.append(fn)
    return fn


# ---------------- Access ----------------

@rule
def search_crawlers_blocked(f: PageFacts):
    """AEO-01: the robots.txt verdict for each AI *search* crawler, named with the product it powers."""
    if f.page_type != "home" or not f.bot_access:
        return []
    blocked = [b for b in AI_SEARCH_CRAWLERS if b != "Googlebot" and f.bot_access.get(b) is False]
    if not blocked:
        return []
    which = ", ".join(f"{b} ({AI_SEARCH_CRAWLERS[b]})" for b in blocked)
    return _f("AEO-01", CRITICAL if any(b in blocked for b in ("OAI-SearchBot", "PerplexityBot", "Claude-SearchBot", "Bingbot")) else WARNING,
              "robots.txt blocks AI search crawlers",
              f"Blocked: {which}. These crawlers decide whether those tools can read and cite your pages. "
              "Blocking training crawlers such as GPTBot or ClaudeBot is a separate choice and doesn't affect this.",
              "In robots.txt, add an 'Allow: /' group for each search crawler you want (for example 'User-agent: OAI-SearchBot'), "
              "and keep any training-crawler blocks if you want them.",
              "Online Store > Themes > Edit code > robots.txt.liquid.")


@rule
def firewall_blocks_bots(f: PageFacts):
    """AEO-02: robots.txt allows a bot but the server or CDN refuses it (common with bot-protection defaults)."""
    if f.page_type != "home" or not f.bot_fetch or f.status != 200:
        return []
    refused = [b for b, code in f.bot_fetch.items() if code in (401, 403, 429, 503) and f.bot_access.get(b, True)]
    if not refused:
        return []
    return _f("AEO-02", CRITICAL, "Your firewall or CDN turns AI search crawlers away",
              f"Your home page loads for browsers, but requests identifying as {', '.join(refused)} got "
              f"{', '.join(str(f.bot_fetch[b]) for b in refused)}. robots.txt allows them, so this is a bot-protection setting.",
              "In your CDN or firewall (for example Cloudflare > Security > Bots, or AI Crawl Control), allow verified AI search crawlers.",
              "Shopify doesn't block these itself: check any Cloudflare or bot-protection app in front of your store.")


# ---------------- Easy to quote ----------------

@rule
def answer_first(f: PageFacts):
    """AEO-03: the first paragraph should say plainly what the page offers or answers."""
    if not _content_page(f) or f.page_type == "product":
        return []
    first = f.first_paragraph
    if not first:
        return _f("AEO-03", WARNING, "No opening paragraph that sums up the page",
                  "AI answers usually quote a short, plain statement near the top of a page. This page has no intro paragraph in its HTML.",
                  "Open with 1-2 sentences (40-60 words) that say what this is, who it's for and the key fact, e.g. "
                  "\"X is a ... that helps ... Prices start at ...\".")
    words = len(first.split())
    if words > 90:
        return _f("AEO-03", TIP, "Opening paragraph is long",
                  f"The first paragraph runs to {words} words, so the key answer is buried.",
                  "Put the one-sentence answer first, then the detail.")
    return []


@rule
def question_headings(f: PageFacts):
    """AEO-04: headings that match how people ask (What/How/Why/Can ...?)."""
    if not _content_page(f) or len(f.sections) < 3 or f.question_headings:
        return []
    return _f("AEO-04", TIP, "No headings phrased as questions",
              f"This page has {len(f.sections)} sections, but none of the headings asks the question a reader (or an AI prompt) would ask.",
              "Turn one or two headings into the questions your customers ask, e.g. \"How long does delivery take?\", "
              "and answer each in the first sentence below it.")


@rule
def walls_of_text(f: PageFacts):
    """AEO-05: very long sections without sub-headings, lists or tables."""
    if not _content_page(f):
        return []
    long_sections = [s for s in f.sections if s["words"] > 450]
    if f.word_count >= 600 and not f.sections:
        return _f("AEO-05", WARNING, "Long page with no sub-headings",
                  f"About {f.word_count} words with no H2/H3 headings, so neither readers nor AI tools can find the part that answers them.",
                  "Break the text into sections with descriptive H2/H3 headings.")
    if long_sections:
        s = long_sections[0]
        return _f("AEO-05", TIP, "Very long section without sub-headings",
                  f"\"{s['heading'][:60]}\" runs to about {s['words']} words.",
                  "Split it with sub-headings, or turn steps and options into a list or table.")
    if f.word_count >= 800 and not f.lists and not f.tables:
        return _f("AEO-05", TIP, "No lists or tables on a long page",
                  "Steps, options, prices and comparisons are easier to quote as a list or table.",
                  "Put steps, features or prices in a list or table.")
    return []


@rule
def faq_for_services(f: PageFacts):
    """AEO-06: key pages of service/education/SaaS sites without any Q&A content (AIR-03 covers shop pages)."""
    if f.site_kind != "site" or not (f.page_type == "home" or f.key_page) or f.has_faq or f.question_headings:
        return []
    path = urlparse(f.final_url).path.lower()
    if f.page_type != "home" and not re.search(r"pric|plan|service|course|product|feature|how-it-works|membership|book", path):
        return []
    return _f("AEO-06", TIP, "No questions answered on this page",
              "AI assistants answer questions like \"how much does it cost?\" or \"how does it work?\" from pages that answer them directly.",
              "Add 4-6 real customer questions with short, direct answers (cost, how it works, who it's for, how to start).")


# ---------------- Trust ----------------

@rule
def author(f: PageFacts):
    """AEO-07: articles and guides should say who wrote them."""
    if not f.is_article or f.status != 200 or f.author:
        return []
    return _f("AEO-07", WARNING, "Article doesn't name an author",
              "Neither the page nor its structured data names an author (a person or your organisation). Google's guidance "
              "and AI answer engines favour content with a clear, accountable author.",
              "Add a visible byline with the author's name and role, and an author in the Article structured data.",
              "Blog posts > set the Author, and make sure your theme shows it.")


@rule
def dates(f: PageFacts):
    """AEO-08: articles should show when they were published or updated."""
    if not f.is_article or f.status != 200 or f.date_modified or f.date_published or f.visible_date:
        return []
    return _f("AEO-08", TIP, "Article has no published or updated date",
              "Readers and AI tools use dates to judge whether information is current.",
              "Show 'Published' or 'Updated' with a date, and add datePublished/dateModified to the Article data.")


@rule
def about_contact(f: PageFacts):
    """AEO-09: a home page should link to About and Contact pages (who is behind the site)."""
    if f.page_type != "home" or f.status != 200 or not f.internal_links:
        return []
    blob = " ".join((l["href"] + " " + l["text"]).lower() for l in f.internal_links)
    missing = [name for name, words in (("About", ("about", "our-story", "our story", "who-we-are", "who we are")),
                                         ("Contact", ("contact", "get in touch", "support")))
               if not any(w in blob for w in words)]
    if "Contact" in missing and f.has_contact_details:
        missing.remove("Contact")  # an email/phone link or ContactPoint data already says how to reach you
    if missing:
        return _f("AEO-09", WARNING, f"No {' or '.join(missing)} page linked from the home page",
                  "AI answer engines and Google look for who runs a site and how to reach them before trusting it.",
                  f"Add a clear {' and '.join(missing)} page and link it from the menu or footer.",
                  "Online Store > Pages, then add them to your footer menu in Navigation.")
    return []


@rule
def hidden_instructions(f: PageFacts):
    """AEO-14: hidden text aimed at AI tools (prompt injection) is manipulation, not optimisation."""
    if not f.hidden_ai_instructions:
        return []
    return _f("AEO-14", CRITICAL, "Hidden text tries to instruct AI tools",
              f"Found hidden text or HTML comments such as \"{f.hidden_ai_instructions[0][:80]}\". AI systems treat this as "
              "manipulation and Google's spam policies cover hidden text; it can get the page ignored.",
              "Remove it. If an app or plugin added it, uninstall the app.")


# ---------------- Clear about who you are ----------------

def _org(f: PageFacts) -> dict | None:
    for it in f.json_ld_items:
        t = it.get("@type")
        types = t if isinstance(t, list) else [t]
        if any(x in ("Organization", "LocalBusiness", "Corporation", "EducationalOrganization", "OnlineStore", "Store",
                     "ProfessionalService", "Brand") or str(x).endswith("Business") for x in types):
            return it
    return f.organization


@rule
def org_schema(f: PageFacts):
    """AEO-10: home page should describe the business as an entity (Organization / LocalBusiness)."""
    if f.page_type != "home" or f.status != 200:
        return []
    org = _org(f)
    if not org:
        return _f("AEO-10", WARNING, "No structured data saying who you are",
                  "Organization (or LocalBusiness) data gives AI tools and Google your official name, logo, contact details "
                  "and social profiles, so they can match mentions of you across the web.",
                  "Add Organization or LocalBusiness JSON-LD to the home page with name, url, logo, contactPoint and sameAs links.",
                  "Many themes add this when your logo and social links are set in Theme settings; otherwise use an SEO app.")
    missing = [k for k in ("name", "url", "logo") if not org.get(k)]
    if missing:
        return _f("AEO-10", TIP, f"Organization data is missing {', '.join(missing)}",
                  "Complete entity data helps AI tools recognise your brand.", f"Add {', '.join(missing)} to the Organization JSON-LD.")
    return []


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


@rule
def name_consistency(f: PageFacts):
    """AEO-11: the brand name in structured data should match the name shown on the site."""
    if f.page_type != "home":
        return []
    org = _org(f)
    name = str((org or {}).get("name") or "")
    shown = f.site_name or ""
    if not name or not shown:
        return []
    a, b = _norm(name), _norm(shown)
    if a and b and a not in b and b not in a:
        return _f("AEO-11", TIP, "Your brand name isn't the same everywhere",
                  f"Structured data says \"{name[:50]}\" but the site name is \"{shown[:50]}\". AI tools match brands by name.",
                  "Use one spelling of your business name in the title, og:site_name and Organization data.")
    return []


# ---------------- Facts and sources ----------------

@rule
def few_facts(f: PageFacts):
    """AEO-12: content pages with no concrete numbers (prices, durations, counts, percentages, years)."""
    if not _content_page(f) or f.page_type == "product" or f.stats_count >= 2:
        return []
    return _f("AEO-12", TIP, "Few concrete facts on the page",
              "AI answers quote specifics: prices, times, sizes, results, numbers of customers. In tests (GEO, KDD 2024), "
              "adding statistics made pages more visible in AI answers.",
              "Add the facts you can stand behind: prices, how long things take, how many customers or results, with dates.")


@rule
def no_sources(f: PageFacts):
    """AEO-13: articles that make claims without citing any outside source."""
    if not f.is_article or not _content_page(f) or f.external_links:
        return []
    return _f("AEO-13", TIP, "Article doesn't cite any sources",
              "Linking to official or original sources (studies, regulators, standards) makes claims checkable; "
              "in the GEO study, citing sources improved visibility in AI answers.",
              "Link the key facts to their original source.")


def run_aeo_rules(f: PageFacts) -> list[Finding]:
    out: list[Finding] = []
    for fn in RULES:
        out += fn(f)
    return out


IMPLEMENTED = sorted({"AEO-%02d" % i for i in range(1, 15)} | SHARED_RULES)


def category_of(rule_id: str) -> str:
    return RULE_CATEGORY.get(rule_id, "answers")


def score(findings: list[dict]) -> dict:
    """Weighted AEO score: each category starts at 100 and loses points per issue (critical 25, warning 10,
    tip 3, info 0), then categories are combined by weight. A checklist score, not a citation forecast."""
    cats = {}
    for key, (label, weight) in CATEGORIES.items():
        mine = [x for x in findings if category_of(x["rule"]) == key]
        c = sum(1 for x in mine if x["severity"] == CRITICAL)
        w = sum(1 for x in mine if x["severity"] == WARNING)
        t = sum(1 for x in mine if x["severity"] == TIP)
        cats[key] = {"label": label, "weight": weight, "score": max(0, 100 - 25 * c - 10 * w - 3 * t),
                     "issues": c + w + t}
    total = round(sum(v["score"] * v["weight"] for v in cats.values()) / sum(v["weight"] for v in cats.values()))
    # A site AI search can't reach at all can't be quoted, however well written.
    if any(x["severity"] == CRITICAL and category_of(x["rule"]) == "access" for x in findings):
        total = min(total, 49)
    return {"score": total, "categories": cats}


def grade(s: int) -> str:
    return "Good" if s >= 85 else "Needs work" if s >= 60 else "Poor"


def summarise(pages: list[dict], facts: list[PageFacts]) -> dict:
    """Site-level AEO result from per-page findings already produced by the audit runner."""
    seen = set()
    findings = []
    for r in pages:
        for x in r.get("aeo_findings", []):
            key = x["rule"] if x["rule"] in SHARED_RULES else (x["rule"], x["title"])
            if key not in seen:
                seen.add(key)
                findings.append({**x, "url": r["url"], "page_type": r["type"]})
    order = {CRITICAL: 0, WARNING: 1, TIP: 2, INFO: 3}
    findings.sort(key=lambda x: (order[x["severity"]], x["rule"]))
    sc = score(findings)
    home = next((f for f in facts if f.page_type == "home"), facts[0] if facts else None)
    crawlers = []
    if home is not None and home.bot_access:
        for b, what in {**AI_SEARCH_CRAWLERS, **AI_TRAINING_CRAWLERS}.items():
            if b in home.bot_access:
                crawlers.append({"bot": b, "powers": what, "kind": "search" if b in AI_SEARCH_CRAWLERS else "training",
                                 "allowed": home.bot_access[b], "http_status": home.bot_fetch.get(b)})
    return {
        "version": AEO_VERSION,
        "score": sc["score"],
        "grade": grade(sc["score"]),
        "categories": sc["categories"],
        "counts": {s: sum(1 for x in findings if x["severity"] == s) for s in order},
        "findings": findings,
        "crawlers": crawlers,
        "llms_txt": home.has_llms_txt if home is not None else None,
        "rules_checked": len(IMPLEMENTED),
        "note": "A readiness checklist, not a forecast of AI citations. Measured AI answers are in the competitor report.",
    }
