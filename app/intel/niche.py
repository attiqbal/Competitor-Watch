"""Work out what a store sells and who it sells to, from its own pages.

Uses the home page title, description and heading plus product names (weighted most, because they
are what the shop actually sells). When search data is on, the keywords Google associates with the
site are folded in, so the niche matches how shoppers actually search.
"""

from __future__ import annotations

import re
from collections import Counter

STOPWORDS = set("""
a an and are as at be best buy by for from get gift gifts handmade hand made home how in into is it its
new of on online official or our out shop shopping store the to uk united kingdom up us we with you your
free delivery shipping sale off welcome all collection collections products product range quality
premium luxury perfect beautiful great ltd limited co com www page site range just more each per pack set
small large medium mini x vs item items order today now day days week this that these those
""".split())

# Words in product names that describe a variant, not the kind of product.
VARIANT_WORDS = set("""
black white grey gray navy blue red green pink purple yellow orange brown beige cream ivory khaki olive
burgundy maroon teal turquoise lilac lavender charcoal silver gold multi multicolour multicolor neon
xs xxs xl xxl xxxl xxxxl size sizes junior senior youth adult one two three four five six pair pairs
oz ozs ml ltr litre litres cm mm kg lb lbs inch inches pk
""".split())

# word -> category, checked in order. Simple on purpose: the label shown to users comes from their own words.
CATEGORIES = [
    ("Home fragrance", {"candle", "candles", "diffuser", "diffusers", "wax", "melts", "incense", "fragrance"}),
    ("Beauty & skincare", {"skincare", "serum", "moisturiser", "moisturizer", "cleanser", "makeup", "lipstick", "beauty", "soap", "balm", "cosmetics"}),
    ("Hair care", {"shampoo", "conditioner", "hair", "wig", "wigs", "extensions"}),
    ("Clothing", {"dress", "dresses", "shirt", "shirts", "tshirt", "t-shirt", "hoodie", "hoodies", "jeans", "jacket", "clothing", "knitwear", "leggings", "activewear", "swimwear", "lingerie"}),
    ("Shoes", {"shoes", "trainers", "boots", "sneakers", "sandals", "slippers"}),
    ("Jewellery & watches", {"necklace", "necklaces", "ring", "rings", "earrings", "bracelet", "bracelets", "jewellery", "jewelry", "watch", "watches"}),
    ("Pet supplies", {"dog", "dogs", "cat", "cats", "pet", "pets", "puppy", "collar", "lead", "harness"}),
    ("Food & drink", {"coffee", "tea", "chocolate", "snacks", "sauce", "spices", "gin", "wine", "beer", "honey", "cheese", "biscuits"}),
    ("Health & supplements", {"vitamins", "supplements", "protein", "collagen", "cbd", "probiotic", "magnesium"}),
    ("Baby & kids", {"baby", "babies", "toddler", "kids", "children", "nursery", "toys", "toy"}),
    ("Home & furniture", {"furniture", "sofa", "chair", "table", "bedding", "cushions", "rug", "rugs", "lamp", "lighting", "throw", "throws", "towels", "kitchen", "mug", "mugs", "ceramics", "planter"}),
    ("Garden", {"garden", "plants", "plant", "seeds", "bulbs", "compost"}),
    ("Sports & outdoors", {"fitness", "gym", "yoga", "cycling", "bike", "running", "camping", "fishing", "golf"}),
    ("Stationery & crafts", {"stationery", "notebook", "notebooks", "pens", "cards", "prints", "print", "wool", "yarn", "craft", "crafts", "fabric"}),
    ("Electronics & accessories", {"phone", "case", "cases", "charger", "cable", "headphones", "speaker", "camera"}),
]

AUDIENCES = [
    ("women", {"women", "womens", "women's", "ladies", "her"}),
    ("men", {"men", "mens", "men's", "him", "gentlemen"}),
    ("parents of babies and children", {"baby", "babies", "kids", "children", "toddler", "nursery"}),
    ("dog and cat owners", {"dog", "dogs", "cat", "cats", "puppy", "pet", "pets"}),
    ("gift buyers", {"gift", "gifts", "hamper", "hampers", "personalised", "personalized"}),
    ("eco-conscious shoppers", {"eco", "vegan", "organic", "sustainable", "natural", "plastic-free", "refill", "zero-waste"}),
]

_WORD = re.compile(r"[a-z][a-z'\-]{1,}")


def _tokens(text: str | None) -> list[str]:
    return [w.strip("'-") for w in _WORD.findall((text or "").lower()) if w.strip("'-")]


def _brand_tokens(domain: str, title: str | None, product_words: set[str]) -> set[str]:
    """Words that are the shop's name rather than what it sells (never words used in product names)."""
    stem = re.sub(r"[^a-z0-9]", "", domain.split(".")[0].lower())
    brand: set[str] = set()
    for part in re.split(r"\s[|–—-]\s|\s*[:|]\s+", title or ""):
        joined = re.sub(r"[^a-z0-9]", "", part.lower())
        if joined and (joined in stem or stem in joined):
            brand |= set(_tokens(part))
    for w in _tokens(title):
        if len(w) >= 3 and stem.startswith(w) and len(stem) > len(w):
            brand.add(w)
    product_stems = {_stem(w) for w in product_words}
    return {w for w in brand if _stem(w) not in product_stems}


def _stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _content_words(tokens: list[str], brand: set[str]) -> list[str]:
    return [t for t in tokens if t not in STOPWORDS and t not in VARIANT_WORDS and t not in brand and not t.isdigit() and len(t) > 2]


def _list_phrases(text: str | None) -> list[str]:
    """Phrases from a list heading: "IELTS, PTE, TOEFL and OET practice tests" -> "ielts practice tests", ...
    Shops and services often name everything they sell in one line like that."""
    t = (text or "").lower().strip()
    if t.count(",") + t.count(" and ") + t.count(" & ") < 1:
        return []
    parts = [p.strip() for p in re.split(r",|\s&\s|\sand\s", t) if p.strip()]
    if len(parts) < 2:
        return []
    last = parts[-1].split()
    heads = [p for p in parts[:-1]]
    if all(len(p.split()) == 1 for p in heads) and len(last) >= 2:
        tail = " ".join(last[1:])
        return [f"{h} {tail}" for h in heads + [last[0]]]
    return [p for p in parts if 1 <= len(p.split()) <= 4]


def product_phrases(names: list[str], brand: set[str], limit: int = 12) -> list[str]:
    """The kinds of product a shop sells, in the words shoppers search with ("padel rackets", "sports bras").

    Product names usually end with the kind of product ("Babolat Air Viper Padel Racket"), so the last real word
    of each name is counted, then paired with the word most often in front of it across products."""
    heads: Counter = Counter()
    pairs: dict[str, Counter] = {}
    forms: dict[str, Counter] = {}
    for name in names:
        # "Short Sleeve Tee - Second Skin", "Training Football, Size 4": the kind of product comes first.
        name = re.split(r"\s[-–—|]\s|,|\(", name)[0]
        words = [w for w in _tokens(name) if w not in VARIANT_WORDS and w not in brand and not w.isdigit()]
        words = [w for w in words if w not in STOPWORDS and len(w) > 1]
        if not words:
            continue
        head = words[-1]
        st = _stem(head)
        heads[st] += 1
        forms.setdefault(st, Counter())[head] += 1
        if len(words) >= 2:
            pairs.setdefault(st, Counter())[words[-2]] += 1
    total = sum(heads.values()) or 1
    out: list[str] = []
    for st, n in heads.most_common():
        if n < 2 and total > 3:
            break
        plural = st + "es" if st.endswith(("s", "x", "ch", "sh")) else (st[:-1] + "ies" if st.endswith("y") and st[-2:-1] not in "aeiou" else st + "s")
        head_word = plural if not forms[st].most_common(1)[0][0].endswith("s") or st.endswith("s") else forms[st].most_common(1)[0][0]
        mods = [(m, k) for m, k in (pairs.get(st) or Counter()).most_common(3) if k >= max(2, n * 0.25)]
        if mods:
            out += [f"{m} {head_word}" for m, _ in mods]
        elif n >= 2:
            out.append(head_word)
        if len(out) >= limit:
            break
    return list(dict.fromkeys(out))


def _dedupe_phrases(phrases: list[str]) -> list[str]:
    """Drop repeats that differ only by plurals ("sports bra" / "sports bras")."""
    seen, out = set(), []
    for ph in phrases:
        key = " ".join(_stem(w) for w in ph.split())
        if key not in seen:
            seen.add(key)
            out.append(ph)
    return out


def detect(site: dict, domain: str, search_keywords: list[dict] | None = None) -> dict:
    """Return {label, category, keywords, audience, terms, seed_searches, product_phrases, ai_prompts}."""
    title = site.get("title") or ""
    products = [p.get("name") for p in site.get("sample_products") or [] if p.get("name")]
    catalogue = site.get("product_names") or []
    product_words = {t for name in products + catalogue for t in _tokens(name)}
    brand = _brand_tokens(domain, title, product_words)

    uni: Counter = Counter()
    bi: Counter = Counter()
    bi_sources: Counter = Counter()
    surface: dict[str, Counter] = {}

    def add(text: str | None, weight: float) -> None:
        words = _content_words(_tokens(text), brand)
        stems = [_stem(w) for w in words]
        for w, st in zip(words, stems):
            surface.setdefault(st, Counter())[w] += 1
        for st in set(stems):
            uni[st] += weight
        for pair in set(zip(stems, stems[1:])):
            key = f"{pair[0]} {pair[1]}"
            bi[key] += weight
            bi_sources[key] += 1

    # The sitemap's product names cover the whole range; spread a fixed weight over them so a big catalogue
    # outweighs the home page title, but a single odd product doesn't.
    per_item = min(1.0, 60 / len(catalogue)) if catalogue else 0
    for text, weight in [(title, 2), (site.get("h1"), 2), (site.get("meta_description"), 1)] + [(n, 3) for n in products] + [(n, per_item) for n in catalogue]:
        add(text, weight)
    for kw in search_keywords or []:
        add(kw.get("keyword"), 1 + min((kw.get("volume") or 0) / 1000, 3))

    def show(stem_phrase: str) -> str:
        """Turn stems back into the words the shop uses; the last word plural if the shop ever uses it so."""
        parts = stem_phrase.split()
        out = []
        for i, st in enumerate(parts):
            forms = surface.get(st) or Counter({st: 1})
            if i == len(parts) - 1:
                plural = [f for f in forms if f != st]
                out.append(plural[0] if plural else forms.most_common(1)[0][0])
            else:
                out.append(st if st in forms else forms.most_common(1)[0][0])
        return " ".join(out)

    top_uni = [w for w, _ in uni.most_common(12)]
    top_bi = [w for w, c in bi.most_common(8) if bi_sources[w] >= 2]
    label = None
    if top_bi and (not top_uni or bi[top_bi[0]] >= uni[top_uni[0]] * 0.5):
        label = show(top_bi[0])
    elif top_uni:
        label = show(top_uni[0])

    words_all = set(uni)
    category = next((name for name, keys in CATEGORIES if words_all & keys), "Online shop")
    audience = [name for name, keys in AUDIENCES if words_all & keys]

    keywords: list[str] = []
    covered: set[str] = set()
    for k in top_bi + top_uni:
        if k in covered:
            continue
        keywords.append(show(k))
        covered |= {k, *k.split()}
    keywords = keywords[:10]

    # What the shop sells, as searches: product kinds from its catalogue, then phrases from its own headings.
    phrases = product_phrases(catalogue or products, brand)
    for text in (site.get("h1"), title):
        for ph in _list_phrases(text):
            words = [w for w in _tokens(ph) if w not in brand]
            if words and len(words) >= 2:
                phrases.append(" ".join(words))
    if not phrases:
        phrases = [k for k in keywords if " " in k][:5]
    phrases = _dedupe_phrases(phrases)[:15]
    if phrases:
        label = phrases[0]  # "padel rackets" says more than "padel" or "training"

    searches = _dedupe_phrases(phrases[:4] + [k for k in keywords if " " in k])[:5]
    prompts = []
    if label:
        prompts = [
            f"What are the best online shops to buy {label} in the UK?",
            f"Which UK brands make the best {label}?",
            f"Where can I buy good quality {label} online with UK delivery?",
        ]

    return {
        "label": label,
        "category": category,
        "keywords": keywords,
        "audience": ", ".join(audience) if audience else None,
        "terms": top_uni,  # word stems, for comparing stores
        "brand_words": sorted(brand),
        "seed_searches": searches,
        "product_phrases": phrases,
        "ai_prompts": prompts,
    }


def similarity(a: dict, b: dict) -> float:
    """0-1 overlap between two stores' niche terms (weighted Jaccard on top words)."""
    ta, tb = set(a.get("terms") or []), set(b.get("terms") or [])
    if not ta or not tb:
        return 0.0
    return round(len(ta & tb) / len(ta | tb), 2)


def price_band(your_median: float | None, competitor_medians: list[float]) -> str | None:
    meds = sorted(m for m in competitor_medians if m)
    if not your_median or not meds:
        return None
    mid = meds[len(meds) // 2]
    if your_median < mid * 0.8:
        return "budget"
    if your_median > mid * 1.25:
        return "premium"
    return "mid-market"
