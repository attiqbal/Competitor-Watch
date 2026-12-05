"""Structured-data validation: the required and recommended properties Google lists for each rich result.

Sources (checked Dec 2026): Google Search Central structured-data docs for Product, Offer/merchant listing,
Review snippet, Breadcrumb, Article, Organization, LocalBusiness, Event, SoftwareApplication, VideoObject,
Recipe, JobPosting, plus schema.org for @context.
Retired by Google, so not validated: Course info (June 2025 simplification) and FAQ (no longer shown from 7 May 2026).
Offer prices are only required where Google shows them: offers inside Product / ProductGroup (merchant listings).

validate(items) returns a list of issues:
    {"type": "Product", "level": "error"|"warning", "property": "offers", "message": "..."}
"error"   = Google says the property is required: without it the rich result can't show.
"warning" = recommended: the result can show, but with less.
"""

from __future__ import annotations

# type -> (required: list of alternatives groups, recommended)
# A required entry "a|b" is satisfied by either property.
RULES: dict[str, tuple[list[str], list[str]]] = {
    "Product": (["name", "offers|review|aggregateRating"], ["image", "description", "brand", "sku|gtin|gtin13|gtin12|gtin8|gtin14|mpn"]),
    "ProductGroup": (["name"], ["hasVariant", "variesBy", "productGroupID"]),
    "Offer": (["price|priceSpecification", "priceCurrency|priceSpecification"], ["availability"]),
    "AggregateOffer": (["lowPrice", "priceCurrency"], ["highPrice", "offerCount"]),
    "AggregateRating": (["ratingValue", "ratingCount|reviewCount"], []),
    "Review": (["author", "reviewRating|reviewBody"], ["datePublished"]),
    "BreadcrumbList": (["itemListElement"], []),
    "Article": (["headline|name"], ["image", "datePublished", "dateModified", "author"]),
    "BlogPosting": (["headline|name"], ["image", "datePublished", "dateModified", "author"]),
    "NewsArticle": (["headline|name"], ["image", "datePublished", "dateModified", "author"]),
    "Organization": (["name"], ["url", "logo"]),
    "LocalBusiness": (["name", "address"], ["telephone", "openingHoursSpecification|openingHours", "geo", "url", "priceRange"]),
    "Event": (["name", "startDate", "location"], ["endDate", "eventStatus", "image", "offers", "description"]),
    "SoftwareApplication": (["name", "offers", "aggregateRating|review"], ["applicationCategory", "operatingSystem"]),
    "VideoObject": (["name", "thumbnailUrl", "uploadDate"], ["description", "duration", "contentUrl|embedUrl"]),
    "Recipe": (["name", "image"], ["recipeIngredient", "recipeInstructions", "author", "aggregateRating"]),
    "JobPosting": (["title", "description", "datePosted", "hiringOrganization", "jobLocation|jobLocationType"],
                   ["validThrough", "baseSalary", "employmentType"]),
    "WebSite": (["name|url"], []),
}
LOCAL_SUBTYPES = ("Store", "Restaurant", "Dentist", "Physician", "AutoRepair", "HealthAndBeautyBusiness", "ProfessionalService",
                  "HomeAndConstructionBusiness", "LegalService", "FinancialService", "SportsActivityLocation",
                  "EducationalOrganization", "ClothingStore", "SportingGoodsStore", "OnlineStore")
PRICE_OK = ("price", "lowPrice", "highPrice")
PRICED_PARENTS = {"Product", "ProductGroup"}  # where Google needs an offer's price (merchant listings)
OFFER_TYPES = {"Offer", "AggregateOffer"}


def _types(item: dict) -> list[str]:
    t = item.get("@type")
    out = t if isinstance(t, list) else [t]
    return [str(x).rsplit("/", 1)[-1] for x in out if x]


def _present(item: dict, prop: str) -> bool:
    v = item.get(prop)
    if v is None:
        return False
    if isinstance(v, str):
        return bool(v.strip())
    if isinstance(v, (list, dict)):
        return bool(v)
    return True


def _check(item: dict, kind: str, out: list[dict], seen: set) -> None:
    required, recommended = RULES[kind]
    for group in required:
        alts = group.split("|")
        if not any(_present(item, a) for a in alts):
            key = (kind, group, "error")
            if key not in seen:
                seen.add(key)
                out.append({"type": kind, "level": "error", "property": group.replace("|", " or "),
                            "message": f"{kind} is missing {' or '.join(alts)}, which Google requires for this rich result."})
    for group in recommended:
        alts = group.split("|")
        if not any(_present(item, a) for a in alts):
            key = (kind, group, "warning")
            if key not in seen:
                seen.add(key)
                out.append({"type": kind, "level": "warning", "property": group.replace("|", " or "),
                            "message": f"{kind} has no {' or '.join(alts)} (recommended by Google)."})
    # Value checks Google's Rich Results Test also flags
    for p in PRICE_OK:
        if _present(item, p):
            try:
                float(str(item[p]).replace(",", ""))
            except ValueError:
                key = (kind, p, "value")
                if key not in seen:
                    seen.add(key)
                    out.append({"type": kind, "level": "error", "property": p,
                                "message": f"{kind} {p} \"{str(item[p])[:20]}\" isn't a number (write 19.99, not £19.99)."})
    if kind == "AggregateRating" and _present(item, "ratingValue"):
        try:
            v, best = float(item["ratingValue"]), float(item.get("bestRating") or 5)
            if v > best or v < float(item.get("worstRating") or 0):
                out.append({"type": kind, "level": "error", "property": "ratingValue",
                            "message": f"Rating {v} is outside the scale (best {best})."})
        except (TypeError, ValueError):
            out.append({"type": kind, "level": "error", "property": "ratingValue", "message": "ratingValue isn't a number."})
    if kind == "BreadcrumbList":
        for el in item.get("itemListElement") or []:
            if isinstance(el, dict) and not (_present(el, "position") and (_present(el, "name") or isinstance(el.get("item"), dict))):
                key = (kind, "listitem", "error")
                if key not in seen:
                    seen.add(key)
                    out.append({"type": kind, "level": "error", "property": "itemListElement",
                                "message": "A breadcrumb step is missing its position or name."})
                break


def _walk(item, depth=0, parents=frozenset()):
    """Every typed object inside an item (offers, ratings, reviews, breadcrumbs...), with its ancestors' types."""
    if depth > 6:
        return
    if isinstance(item, list):
        for x in item:
            yield from _walk(x, depth + 1, parents)
    elif isinstance(item, dict):
        mine = parents
        if item.get("@type"):
            yield item, parents
            mine = parents | set(_types(item))
        for k, v in item.items():
            if k in ("@graph", "@context"):
                continue
            if isinstance(v, (dict, list)):
                yield from _walk(v, depth + 1, mine)


def validate(items: list[dict]) -> list[dict]:
    out: list[dict] = []
    seen: set = set()
    done: set[int] = set()
    for top in items:
        if not isinstance(top, dict):
            continue
        for item, parents in _walk(top):
            if id(item) in done:
                continue
            done.add(id(item))
            for kind in _types(item):
                if kind in OFFER_TYPES and not (parents & PRICED_PARENTS or item.get("itemOffered")):
                    continue  # e.g. an Offer on an Organization or Course: Google shows no price for it
                if kind == "Product" and "ProductGroup" in parents:
                    continue  # a variant inherits name, brand, description from its ProductGroup; its offers are still checked
                if kind in RULES:
                    _check(item, kind, out, seen)
                elif kind in LOCAL_SUBTYPES and kind != "OnlineStore":
                    _check(item, "LocalBusiness", out, seen)
    return out[:30]
