"""Each site's best search opportunities, ranked by the Google visits they could add.

Three kinds, all from DataForSEO Labs data the report already fetches (no extra calls):

* ``striking``: searches you already rank 4-30 for. A better page can move these to the top 3.
* ``weak_rivals``: searches your checked competitors rank for, but none of them in the top 10.
  The first page is open, so a good page can win it.
* ``gap``: searches a competitor ranks in the top 10 for and you don't rank for at all.

It also cleans the competitor keyword gaps ("missed searches"). Ordered by volume from big sites, those
were mostly other brands' names ("h&m", "dr martens") and off-topic head terms ("halloween costume").
Now a search must be about what you sell, not navigational, and not anyone's brand.

The visit numbers are estimates: monthly searches x the typical share of clicks at a Google position.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

# Typical share of clicks by Google position (rounded from published click-through studies).
# Kept deliberately conservative; it's only used to rank opportunities and give a rough size.
CTR = {1: 0.28, 2: 0.15, 3: 0.10, 4: 0.07, 5: 0.05, 6: 0.04, 7: 0.03, 8: 0.025, 9: 0.02, 10: 0.02}

# How likely a decent page is to get there, by kind. Used for ordering, never shown as a number.
LIKELIHOOD = {"striking_close": 0.9, "striking": 0.75, "striking_far": 0.55, "weak_rivals": 0.5, "gap": 0.3}

STOP = set("""
a an and are as at be best buy by for from get how i in into is it its me my near of on online or the to uk
what when where which who why with you your vs cheap good new free sale shop store official
""".split())
# Words too generic to make a search "about what you sell" on their own.
GENERIC = set("""
women woman womens men man mens ladies kids girls boys clothing clothes wear uniform apparel product products
online website site page test tests exam exams price prices deal deals discount near uk london
""".split())
BRAND_PATH = re.compile(r"/(brands?|designers?|sellers?|vendors?|labels?)/", re.I)
# Pages that rank by accident (policies, order tracking) aren't worth improving for search.
UTILITY_PATH = re.compile(r"/(policies|account|cart|checkout|search)\b|/pages/(track|contact|shipping|delivery|returns?|refund|terms|privacy)", re.I)
KIND_ORDER = {"striking": 0, "weak_rivals": 1, "gap": 2}
PER_KIND = {"striking": 5, "weak_rivals": 3, "gap": 3}
# Rank we size each kind's gain at: realistic for a small site, not a promise.
TARGET = {"striking": 3, "weak_rivals": 5, "gap": 10}


# ---------- words ----------

def _norm(text: str) -> str:
    t = (text or "").lower().replace("&", " and ")
    t = re.sub(r"\bt[\s\-]?shirts?\b", "tshirt", t)
    return t


def stem(word: str) -> str:
    w = word.strip("'-")
    if w.endswith("'s"):
        w = w[:-2]
    if len(w) > 6 and (w.endswith("ized") or w.endswith("ised")):  # oversized -> oversize
        return w[:-1]
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def words(text: str) -> list[str]:
    return [stem(w) for w in re.findall(r"[a-z0-9][a-z0-9']*", _norm(text)) if stem(w) and stem(w) not in STOP]


def brand_stems(domain: str, extra: list[str] | None = None) -> set[str]:
    """Stems that name a site: its domain's first label ("test-english" -> "testenglish") plus its brand words."""
    first = re.sub(r"[^a-z0-9]", "", (domain or "").lower().removeprefix("www.").split(".")[0])
    out = {stem(first)} if len(first) >= 3 else set()
    for w in extra or []:  # a brand name like "Urban Outfitters" is matched as one joined word
        j = re.sub(r"[^a-z0-9]", "", _norm(w).replace(" and ", ""))
        if len(j) >= 3:
            out.add(stem(j))
    return out - GENERIC


def own_brand_stems(domain: str, brand_words: list[str], site: dict) -> set[str]:
    """Your own name's words. Niche detection's brand words are only trusted when they're part of the
    domain and not used to describe what you sell ("mock" in mocktestroom.com is a product word)."""
    label = re.sub(r"[^a-z0-9]", "", (domain or "").lower().removeprefix("www.").split(".")[0])
    selling = set(words(" ".join([site.get("h1") or "", site.get("meta_description") or ""]
                                 + [p.get("name") or "" for p in site.get("sample_products") or []])))
    keep = [w for w in brand_words or [] if w.lower() in label and stem(w.lower()) not in selling]
    return brand_stems(domain, keep)


def is_own_brand(keyword: str, domain: str, brands: set[str]) -> bool:
    """A search for you by name: it uses a brand word, or its words spell out most of your domain."""
    if is_brand_query(keyword, brands):
        return True
    label = re.sub(r"[^a-z0-9]", "", (domain or "").lower().removeprefix("www.").split(".")[0])
    covered = sum(len(t) for t in set(re.findall(r"[a-z0-9]+", _norm(keyword))) if len(t) >= 3 and t in label)
    return bool(label) and covered / len(label) >= 0.75


def is_brand_query(keyword: str, brands: set[str]) -> bool:
    toks = words(keyword)
    joined = "".join(toks)
    return any(t in brands for t in toks) or any(len(b) >= 5 and b in joined for b in brands)


def vocabulary(niche: dict, site: dict, my_keywords: list[str], brands: set[str]) -> set[str]:
    """Words that describe what this site sells, from its own pages and the searches it already ranks for."""
    vocab: set[str] = set()
    for t in (niche.get("terms") or []) + (niche.get("keywords") or []) + [niche.get("label") or ""]:
        vocab |= set(words(t))
    for f in ("title", "meta_description", "h1"):
        vocab |= set(words(site.get(f) or ""))
    for p in site.get("sample_products") or []:
        vocab |= set(words(p.get("name") or ""))
    for k in my_keywords:
        if not is_brand_query(k, brands):
            vocab |= set(words(k))
    return {w for w in vocab if len(w) >= 3 and not w.isdigit()} - brands - GENERIC


def relevance(keyword: str, vocab: set[str]) -> float:
    """Share of the search's meaningful words that are about what you sell (0-1). Needs one non-generic match."""
    toks = [t for t in words(keyword) if not t.isdigit()]
    if not toks:
        return 0.0
    hits = [t for t in toks if t in vocab]
    if not hits or toks[-1] not in vocab | GENERIC:  # the last word is usually the thing searched for: "gym BAG"
        return 0.0
    return sum(1 for t in toks if t in vocab or t in GENERIC) / len(toks)


def _similar(a: str, b: str, vocab: set[str]) -> bool:
    """Same search in other words: same words, or the only differences are words that don't say what you sell
    ("ielts online test" ~ "ielts exam online test", but "test practice" !~ "ielts test practice")."""
    x, y = set(words(a)), set(words(b))
    return bool(x and y) and (x == y or not ((x ^ y) & vocab)) and bool(x & y)


def ctr(rank: int | None) -> float:
    if not rank or rank > 30:
        return 0.0
    if rank <= 10:
        return CTR[rank]
    return 0.01 if rank <= 20 else 0.004


def path_of(url: str | None) -> str:
    if not url:
        return ""
    p = urlparse(url)
    return (p.path or "/") if p.netloc else url


def page_kind(url: str | None) -> str:
    p = path_of(url).lower()
    if "/products/" in p or "/product/" in p:
        return "product page"
    if "/collections/" in p or "/category/" in p or "/categories/" in p:
        return "collection page"
    if "/blog" in p or "/news/" in p or "/guides/" in p or "/articles/" in p:
        return "article"
    if p in ("", "/"):
        return "home page"
    return "page"


# ---------- missed searches ----------

def clean_gaps(rows_by_competitor: dict[str, list[dict]], *, you: str, my_rankings: dict, vocab: set[str],
               brands: set[str], own_brands: set[str] | None = None) -> tuple[list[dict], dict]:
    """Merge each competitor's keyword-gap rows into one list of real, on-topic missed searches.

    Returns (gaps, dropped) where dropped counts why rows were left out, so the report can say so."""
    dropped = {"brand": 0, "off_topic": 0, "other_language": 0}
    gaps: dict[str, dict] = {}
    for comp, rows in rows_by_competitor.items():
        for row in rows:
            kw = row.get("keyword")
            if not kw:
                continue
            if re.search(r"[^\x00-\x7f]", kw):  # DataForSEO's is_another_language flag is unreliable ("ielts online test")
                dropped["other_language"] += 1
                continue
            if (row.get("intent") == "navigational" or is_brand_query(kw, brands) or is_own_brand(kw, you, own_brands or set())
                    or BRAND_PATH.search(row.get("url") or "")):
                dropped["brand"] += 1
                continue
            rel = relevance(kw, vocab)
            if rel < 0.7 or len([t for t in words(kw) if not t.isdigit()]) < 2:  # one-word head terms ("listening") are too broad
                dropped["off_topic"] += 1
                continue
            g = gaps.setdefault(kw, {
                "keyword": kw, "volume": row.get("volume") or 0, "intent": row.get("intent"),
                "difficulty": row.get("difficulty"), "relevance": round(rel, 2),
                "your_rank": (my_rankings.get(kw) or {}).get("rank"), "competitors": [],
            })
            if all(c["domain"] != comp for c in g["competitors"]):
                g["competitors"].append({"domain": comp, "rank": row.get("rank"), "url": row.get("url")})
    for g in gaps.values():
        g["competitors"].sort(key=lambda c: c.get("rank") or 99)
    return list(gaps.values()), dropped


# ---------- opportunities ----------

def _your_page_for(keyword: str, my_rankings: dict, site: dict) -> str | None:
    """One of your pages that's already about this search (from your rankings or sampled products)."""
    best, best_score = None, 0.0
    target = set(words(keyword))
    if not target:
        return None
    for k, v in my_rankings.items():
        if v.get("url"):
            s = len(target & set(words(k))) / len(target)
            if s > best_score:
                best, best_score = v["url"], s
    for p in site.get("sample_products") or []:
        if p.get("url"):
            s = len(target & set(words(p.get("name") or ""))) / len(target)
            if s > best_score:
                best, best_score = p["url"], s
    return best if best_score >= 0.67 else None


def _striking_action(kw: str, rank: int, url: str | None) -> str:
    kind = page_kind(url)
    where = f"{path_of(url)} ({kind})" if url else "the page that ranks"
    extra = {
        "product page": "add fit, fabric, sizing and care details and a short FAQ",
        "collection page": "add 100-200 words of intro text above the products and a short FAQ below",
        "article": "answer the follow-up questions people ask",
        "home page": "or better, give it its own collection or landing page",
    }.get(kind, "add a section that answers it and a short FAQ")
    goal = "onto page one" if rank > 10 else "into the top 3"
    return f"Move it {goal}: on {where}, use \"{kw}\" in the page title, main heading and first sentence; {extra}; link to it from your menu or home page."


def _new_page_action(kw: str, intent: str | None, mine: str | None, model: dict | None) -> str:
    if mine:
        first = f"Target it with {path_of(mine)} ({page_kind(mine)}): use \"{kw}\" in its title and main heading, and add a section that answers it."
    elif intent in ("transactional", "commercial"):
        first = f"Create (or improve) a collection or landing page for \"{kw}\", with the phrase in its title, main heading and first sentence, and link to it from your menu."
    else:
        first = f"Create (or improve) a page that answers \"{kw}\", with the phrase in its title and main heading, and link to it from your home page."
    if model and model.get("url"):
        first += f" The page to beat is {model['domain']}{path_of(model['url'])} (#{model['rank']}): cover what it covers, then more."
    return first


def build(*, domain: str, my_rankings: dict, gaps: list[dict], own_brands: set[str], site: dict, vocab: set[str]) -> list[dict]:
    """Ranked opportunities, easiest first: searches you're close on, then ones your rivals are weak on, then ones they win.

    Each: {kind, keyword, volume, your_rank, target_rank, visits_now, visits_gain, page, rivals, related, action, effort}."""
    cands: list[dict] = []

    for kw, v in my_rankings.items():
        rank = v.get("rank")
        if (not rank or rank < 4 or rank > 30 or v.get("intent") == "navigational"
                or is_own_brand(kw, domain, own_brands) or UTILITY_PATH.search(v.get("url") or "")):
            continue
        vol = v.get("volume") or 0
        band = "striking_close" if rank <= 10 else ("striking" if rank <= 20 else "striking_far")
        cands.append({
            "kind": "striking", "band": band, "keyword": kw, "volume": vol, "your_rank": rank,
            "visits_now": round(vol * ctr(rank), 1), "gain": vol * (ctr(TARGET["striking"]) - ctr(rank)),
            "page": v.get("url"), "difficulty": v.get("difficulty"), "intent": v.get("intent"), "rivals": [],
            "action": _striking_action(kw, rank, v.get("url")),
        })

    for g in gaps:
        rivals = [c for c in g.get("competitors") or [] if c.get("rank")]
        if not rivals or g.get("your_rank"):
            continue
        best = rivals[0]
        kind = "weak_rivals" if best["rank"] > 10 else "gap"
        diff = g.get("difficulty")
        ease = 1 - (diff / 100) * 0.6 if isinstance(diff, (int, float)) else 0.8
        vol = g.get("volume") or 0
        mine = _your_page_for(g["keyword"], my_rankings, site)
        cands.append({
            "kind": kind, "band": kind, "keyword": g["keyword"], "volume": vol, "your_rank": None,
            "visits_now": 0, "gain": vol * ctr(TARGET[kind]) * ease, "page": mine,
            "difficulty": diff, "intent": g.get("intent"), "rivals": rivals[:3],
            "action": _new_page_action(g["keyword"], g.get("intent"), mine, best),
        })

    cands.sort(key=lambda c: -c["gain"] * LIKELIHOOD[c["band"]])

    # Fold near-identical searches ("ielts online test", "ielts exam online test") into the best one.
    # Variants usually share one search-volume figure, so they're listed but not added to the gain.
    out: list[dict] = []
    for c in cands:
        home = next((o for o in out if o["kind"] == c["kind"] and _similar(o["keyword"], c["keyword"], vocab)), None)
        if home is not None:
            home["related"].append({"keyword": c["keyword"], "volume": c["volume"], "your_rank": c["your_rank"]})
            if c["your_rank"] and c["your_rank"] < (home["best_rank"] or 99):
                home["best_rank"] = c["your_rank"]
            continue
        if sum(1 for o in out if o["kind"] == c["kind"]) < PER_KIND[c["kind"]]:
            out.append({**c, "related": [], "best_rank": c["your_rank"]})
    out.sort(key=lambda o: KIND_ORDER[o["kind"]])  # stable: keeps the gain order inside each kind
    for o in out:
        o["visits_gain"] = max(1, round(o.pop("gain"))) if o["volume"] else 0
        o["target_rank"] = TARGET[o["kind"]]
        o["effort"] = {"striking_close": "quick", "striking": "quick", "striking_far": "medium",
                       "weak_rivals": "medium", "gap": "big"}[o.pop("band")]
        o.pop("best_rank", None)
    return out
