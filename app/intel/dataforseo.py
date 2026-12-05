"""DataForSEO v3 client: rankings, competitors, keyword gaps, traffic, backlinks, AI-search answers.

Modes (DATAFORSEO_MODE):
- live     real API (default when DATAFORSEO_LOGIN and DATAFORSEO_PASSWORD are set)
- sandbox  DataForSEO's free sandbox: dummy numbers, real response shape (needs the same login)
- demo     recorded responses from app/intel/fixtures/, no account needed. Clearly marked as sample data.
- off      no search data (default without a login)

Every response is cached in SQLite (Labs data for 7 days, live SERP and AI answers for 1 day), every
paid call is logged with its cost, and calls stop once DATAFORSEO_DAILY_BUDGET_USD is spent.
Docs: https://docs.dataforseo.com/v3/
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app import config
from app.intel import store

log = logging.getLogger(__name__)

FIXTURES = Path(__file__).parent / "fixtures"
LABS_TTL = timedelta(days=7)
LIVE_TTL = timedelta(days=1)


class BudgetExceeded(RuntimeError):
    pass


class DataForSEOError(RuntimeError):
    pass


def mode() -> str:
    m = config.env("DATAFORSEO_MODE").lower()
    if m in {"live", "sandbox", "demo", "off"}:
        if m in {"live", "sandbox"} and not (config.DATAFORSEO_LOGIN and config.DATAFORSEO_PASSWORD):
            return "off"
        return m
    if config.DATAFORSEO_LOGIN and config.DATAFORSEO_PASSWORD:
        return "sandbox" if config.env("DATAFORSEO_SANDBOX") == "1" else "live"
    return "off"


def enabled() -> bool:
    return mode() != "off"


def daily_budget() -> float:
    return float(config.env("DATAFORSEO_DAILY_BUDGET_USD", "5"))


def location() -> dict:
    return {"location_code": config.DATAFORSEO_LOCATION_CODE, "language_code": config.env("DATAFORSEO_LANGUAGE", "en")}


# ---------- transport ----------

def _key(path: str, task: dict) -> str:
    raw = path + "|" + json.dumps(task, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def _fixture(path: str, task: dict) -> dict:
    """Recorded response for a path. Fixture files may contain {{target}}, {{target2}} and {{keyword}}
    placeholders, which are filled from the request so sample data lines up with the site analysed."""
    name = path.replace("/", "__") + ".json"
    file = FIXTURES / name
    if not file.exists():
        raise DataForSEOError(f"No recorded sample for {path}")
    text = file.read_text()
    subs = {
        "target": task.get("target") or task.get("target1") or "",
        "target2": task.get("target2") or "",
        "keyword": task.get("keyword") or task.get("user_prompt") or "",
    }
    targets = task.get("targets") or []
    if targets:
        subs["target"] = targets[0]
    for k, v in subs.items():
        text = text.replace("{{" + k + "}}", json.dumps(str(v))[1:-1])
    body = json.loads(text)
    if len(targets) > 1:  # bulk endpoints: one recorded item, repeated per requested target
        result = body["tasks"][0]["result"][0]
        template = json.dumps(result["items"][0])
        result["items"] = [json.loads(template.replace(json.dumps(targets[0])[1:-1], json.dumps(t)[1:-1])) for t in targets]
    return body


def _http(path: str, task: dict) -> dict:
    base = "https://sandbox.dataforseo.com/v3" if mode() == "sandbox" else "https://api.dataforseo.com/v3"
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            resp = httpx.post(
                f"{base}/{path}",
                json=[task],
                auth=(config.DATAFORSEO_LOGIN, config.DATAFORSEO_PASSWORD),
                timeout=120,
            )
            if resp.status_code >= 500 or resp.status_code == 429:
                raise DataForSEOError(f"HTTP {resp.status_code}")
            resp.raise_for_status()
            return resp.json()
        except (httpx.TransportError, DataForSEOError) as exc:
            last_exc = exc
            time.sleep(2 ** attempt)
    raise DataForSEOError(f"DataForSEO unreachable: {last_exc}")


def call(path: str, task: dict, ttl: timedelta = LABS_TTL) -> dict:
    """Run one task and return its result object (result[0]), or {} when there is no result.

    Raises DataForSEOError on API errors and BudgetExceeded when today's budget is spent."""
    m = mode()
    if m == "off":
        raise DataForSEOError("Search data is off (no DataForSEO login).")
    key = _key(f"{m}:{path}", task)
    if m != "demo":
        cached = store.cache_get(key, ttl)
        if cached is not None:
            return cached
    if m == "live" and store.spend_since(24) >= daily_budget():
        raise BudgetExceeded("Today's search-data budget is used up; try again tomorrow.")

    body = _fixture(path, task) if m == "demo" else _http(path, task)
    if body.get("status_code") not in (None, 20000):
        raise DataForSEOError(body.get("status_message") or "DataForSEO error")
    tasks = body.get("tasks") or []
    if not tasks:
        raise DataForSEOError(body.get("status_message") or "DataForSEO returned no task")
    t = tasks[0]
    if m == "live":
        store.record_usage("dataforseo", path, t.get("cost") or body.get("cost") or 0)
    if t.get("status_code") != 20000:
        # 40102 = "No Search Results" — a valid, empty answer.
        if t.get("status_code") == 40102:
            result = {}
        else:
            raise DataForSEOError(f"DataForSEO: {t.get('status_message')} ({t.get('status_code')})")
    else:
        result = (t.get("result") or [{}])[0] or {}
        if path.startswith("on_page/") and isinstance(result, dict) and t.get("id"):
            result["_task_id"] = t["id"]  # On-Page raw HTML is looked up by the task id
    if m != "demo":
        store.cache_put(key, path, result)
    return result


# ---------- helpers ----------

def clean_domain(value: str | None) -> str:
    if not value:
        return ""
    v = value.strip().lower()
    if "://" in v:
        v = urlparse(v).netloc
    v = v.split("/")[0]
    return v[4:] if v.startswith("www.") else v


GOOGLE_HOSTS = {"google.com", "google.co.uk"}
_DOMAIN_LIKE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")


_GOOGLE = re.compile(r"(^|\.)(google\.[a-z.]+|googleusercontent\.com|vertexaisearch\.cloud\.google\.com|gstatic\.com)$")


def _is_google(domain: str) -> bool:
    domain = domain or ""
    return domain in GOOGLE_HOSTS or domain.startswith("google.") or bool(_GOOGLE.search(domain))


def result_site(item: dict) -> tuple[str, str | None]:
    """(domain, url) of one Google result.

    Google now sends result links through google.com/goto redirects, and DataForSEO passes those on: the
    item's domain and url say google.com. The real site is still in the breadcrumb
    ("https://padelmarket.com › blogs") or the website name. Returns ("", None) when it can't be told."""
    domain = clean_domain(item.get("domain") or item.get("url"))
    url = item.get("url")
    if domain and not _is_google(domain):
        return domain, url
    crumb = (item.get("breadcrumb") or "").strip()
    if crumb.startswith("http"):
        base = crumb.split()[0].rstrip("›·").strip()
        d = clean_domain(base)
        if d and not _is_google(d):
            return d, base  # the breadcrumb's path is display text, not a real path, so link the site itself
    for name in (item.get("website_name"), item.get("source")):
        d = clean_domain(name)
        if d and _DOMAIN_LIKE.match(d) and not _is_google(d):
            return d, f"https://{d}"
    return "", None


def _organic(metrics: dict | None) -> dict:
    o = ((metrics or {}).get("organic")) or {}
    out = {"traffic": round(o.get("etv") or 0), "keywords": o.get("count") or 0}
    if "pos_1" in o:  # bulk traffic estimates carry only etv and count
        top3 = (o.get("pos_1") or 0) + (o.get("pos_2_3") or 0)
        out.update(top3=top3, top10=top3 + (o.get("pos_4_10") or 0))
    if o.get("estimated_paid_traffic_cost") is not None:
        out["traffic_value"] = round(o["estimated_paid_traffic_cost"])
    return out


def _keyword_row(kd: dict, serp: dict | None = None) -> dict:
    info = kd.get("keyword_info") or {}
    props = kd.get("keyword_properties") or {}
    intent = (kd.get("search_intent_info") or {}).get("main_intent")
    row = {
        "keyword": kd.get("keyword"),
        "volume": info.get("search_volume") or 0,
        "cpc": info.get("cpc"),
        "difficulty": props.get("keyword_difficulty"),
        "intent": intent,
    }
    if serp is not None:
        row["rank"] = serp.get("rank_group")
        row["url"] = serp.get("url") or serp.get("relative_url")
        row["etv"] = serp.get("etv")
    return row


# ---------- Labs: domains ----------

def overview(domain: str) -> dict:
    res = call("dataforseo_labs/google/domain_rank_overview/live", {"target": domain, **location()})
    items = res.get("items") or []
    return _organic(items[0].get("metrics") if items else None)


def competitors(domain: str, limit: int = 30) -> list[dict]:
    """Domains that rank for the same Google searches, with their search metrics."""
    res = call(
        "dataforseo_labs/google/competitors_domain/live",
        {"target": domain, **location(), "item_types": ["organic"], "exclude_top_domains": True, "limit": limit},
    )
    out = []
    for it in res.get("items") or []:
        d = clean_domain(it.get("domain"))
        if not d:
            continue
        out.append({
            "domain": d,
            **_organic(it.get("full_domain_metrics")),
            "shared_keywords": it.get("intersections") or 0,
            "avg_position": round(it.get("avg_position") or 0, 1) or None,
        })
    return out


def serp_competitors(keywords: list[str], limit: int = 100) -> list[dict]:
    """Sites that rank for a list of searches (up to 200), from DataForSEO Labs' stored Google results.

    One cheap call instead of one live search per keyword, so discovery can look at every product search a
    shop cares about, even when the shop itself ranks for none of them yet."""
    kws = list(dict.fromkeys(k.strip().lower() for k in keywords if k and k.strip()))[:200]
    if not kws:
        return []
    res = call(
        "dataforseo_labs/google/serp_competitors/live",
        {"keywords": kws, **location(), "item_types": ["organic"], "include_subdomains": True, "limit": limit},
    )
    out = []
    for it in res.get("items") or []:
        d = clean_domain(it.get("domain"))
        if not d or _is_google(d):
            continue
        positions = it.get("keywords_positions") or {}
        out.append({
            "domain": d,
            "keywords_count": it.get("keywords_count") or len(positions),
            "avg_position": it.get("avg_position"),
            "visibility": it.get("visibility") or 0,
            "etv_on_keywords": round(it.get("etv") or 0),
            "positions": {k: min(v) if isinstance(v, list) and v else v for k, v in positions.items()},
        })
    return out


def ranked_keywords(domain: str, limit: int = 200, max_rank: int = 30) -> dict[str, dict]:
    """{keyword: {rank, volume, url, difficulty, intent, cpc}} for the domain's biggest keywords."""
    res = call(
        "dataforseo_labs/google/ranked_keywords/live",
        {
            "target": domain,
            **location(),
            "limit": limit,
            "order_by": ["keyword_data.keyword_info.search_volume,desc"],
            "filters": ["ranked_serp_element.serp_item.rank_group", "<=", max_rank],
        },
    )
    out = {}
    for it in res.get("items") or []:
        kd = it.get("keyword_data") or {}
        serp = ((it.get("ranked_serp_element") or {}).get("serp_item")) or {}
        row = _keyword_row(kd, serp)
        if row["keyword"]:
            out[row["keyword"]] = {k: v for k, v in row.items() if k != "keyword"}
    return out


def keyword_gap(competitor: str, you: str, limit: int = 100) -> list[dict]:
    """Searches where `competitor` ranks in the top 20 and `you` don't rank at all."""
    res = call(
        "dataforseo_labs/google/domain_intersection/live",
        {
            "target1": competitor,
            "target2": you,
            **location(),
            "intersections": False,
            "limit": limit,
            "order_by": ["keyword_data.keyword_info.search_volume,desc"],
            "filters": ["first_domain_serp_element.rank_group", "<=", 20],
        },
    )
    out = []
    for it in res.get("items") or []:
        kd = it.get("keyword_data") or {}
        first = it.get("first_domain_serp_element") or {}
        row = _keyword_row(kd, first)
        if row["keyword"]:
            out.append(row)
    return out


def site_keywords(domain: str, limit: int = 50) -> list[dict]:
    """Keywords Google associates with a site (whether or not it ranks yet)."""
    res = call(
        "dataforseo_labs/google/keywords_for_site/live",
        {"target": domain, **location(), "limit": limit, "order_by": ["keyword_info.search_volume,desc"]},
    )
    out = []
    for it in res.get("items") or []:
        row = _keyword_row(it)
        if row["keyword"]:
            out.append(row)
    return out


def traffic_estimates(domains: list[str]) -> dict[str, dict]:
    """Organic traffic for up to 1,000 domains in one cheap call."""
    if not domains:
        return {}
    res = call(
        "dataforseo_labs/google/bulk_traffic_estimation/live",
        {"targets": domains[:1000], **location(), "item_types": ["organic"]},
    )
    out = {}
    for it in res.get("items") or []:
        out[clean_domain(it.get("target"))] = _organic(it.get("metrics"))
    return out


# ---------- backlinks ----------

def backlinks(domain: str) -> dict:
    res = call("backlinks/summary/live", {"target": domain, "include_subdomains": True})
    return {
        "backlinks": res.get("backlinks") or 0,
        "referring_domains": res.get("referring_domains") or 0,
        "domain_rank": res.get("rank") or 0,
    }


# ---------- live Google results ----------

def serp(keyword: str, depth: int = 20) -> dict:
    """Live Google results for one search: organic listings plus the AI Overview, if one shows."""
    res = call(
        "serp/google/organic/live/advanced",
        {"keyword": keyword, **location(), "device": "desktop", "depth": depth, "load_async_ai_overview": True},
        ttl=LIVE_TTL,
    )
    organic, overview_refs, overview_text, shopping = [], [], [], []
    for it in res.get("items") or []:
        kind = it.get("type")
        if kind == "organic":
            site, link = result_site(it)
            if not site:
                continue
            organic.append({
                "domain": site,
                "url": link,
                "rank": it.get("rank_group"),
                "title": it.get("title"),
            })
        elif kind == "ai_overview":
            text, refs = _overview_parts(it)
            overview_text.append(text)
            overview_refs += refs
        elif kind in ("popular_products", "shopping", "paid"):
            shopping.append({"type": kind, "domain": result_site(it)[0], "title": it.get("title")})
    return {
        "keyword": keyword,
        "organic": organic,
        "ai_overview": {"present": bool(overview_refs or any(overview_text)), "text": "\n".join(t for t in overview_text if t), "references": _dedupe(overview_refs)},
        "ads_and_shopping": shopping,
    }


def _overview_parts(item: dict) -> tuple[str, list[dict]]:
    """Text and cited sites of one AI Overview / AI Mode block (references sit on the block and on its elements)."""
    texts = [sub.get("markdown") or sub.get("text") for sub in item.get("items") or [] if sub.get("markdown") or sub.get("text")]
    text = item.get("markdown") or "\n".join(texts)
    refs = []
    for ref in (item.get("references") or []) + [r for sub in item.get("items") or [] for r in sub.get("references") or []]:
        # Unwrap google.com/url?url=... redirects first; if the link stays on Google, fall back to the
        # breadcrumb or website name, as for organic results.
        link = real_link(ref.get("url"))
        domain = clean_domain(link) if link else ""
        if not domain or _is_google(domain):
            domain, link = result_site(ref)
        refs.append({"domain": domain, "url": link, "title": ref.get("title") or ref.get("source"), "source": ref.get("source")})
    return text or "", refs


def real_link(url: str | None) -> str | None:
    """The site a link really points to. Google wraps some links in redirects (google.com/url?url=...,
    /search?q=...); those are unwrapped, and links that stay on Google (a search page, a grounding
    redirect) return None, because they say nothing about which site was cited."""
    if not url:
        return None
    parsed = urlparse(url)
    if not _is_google(clean_domain(parsed.netloc)):
        return url
    from urllib.parse import parse_qs

    q = parse_qs(parsed.query)
    for key in ("url", "q", "u"):
        for v in q.get(key) or []:
            if v.startswith("http") and not _is_google(clean_domain(v)):
                return v
    return None


def ai_mode(keyword: str) -> dict:
    """Google AI Mode answer for a search: its text and the sites it cites."""
    res = call("serp/google/ai_mode/live/advanced", {"keyword": keyword, **location(), "device": "desktop"}, ttl=LIVE_TTL)
    text, refs = [], []
    for it in res.get("items") or []:
        if it.get("type") == "ai_overview":
            t, r = _overview_parts(it)
            text.append(t)
            refs += r
    return {"text": "\n".join(t for t in text if t), "references": _dedupe(refs)}


LLM_ENGINES = {
    "chatgpt": "ai_optimization/chat_gpt/llm_responses",
    "gemini": "ai_optimization/gemini/llm_responses",
}
# Preferred models, cheapest good one first. DataForSEO retires model names (the live run on 2026-12-04 got
# "Invalid Field: 'model_name'" for gemini-2.5-flash), so the real list is read from its free models endpoint.
MODEL_PREFERENCE = {
    "chatgpt": [r"^gpt-4\.1-mini$", r"^gpt-4o-mini$", r"^gpt-5(\.\d+)?-mini$", r"mini"],
    "gemini": [r"^gemini-[\d.]+-flash$", r"^gemini-[\d.]+-flash(-latest)?$", r"flash(?!.*lite)", r"flash"],
}
DEFAULT_MODELS = {"chatgpt": "gpt-4.1-mini", "gemini": "gemini-2.5-flash"}
MODELS_TTL = timedelta(days=7)


def _version_key(name: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", name)[:3])


def llm_models(engine: str) -> list[dict]:
    """[{model_name, web_search_supported}] from DataForSEO's free models list (cached for a week)."""
    if mode() not in ("live", "sandbox"):
        return []
    path = f"{LLM_ENGINES[engine]}/models"
    key = _key(f"{mode()}:{path}", {})
    cached = store.cache_get(key, MODELS_TTL)
    if cached is not None:
        return cached.get("models") or []
    base = "https://sandbox.dataforseo.com/v3" if mode() == "sandbox" else "https://api.dataforseo.com/v3"
    resp = httpx.get(f"{base}/{path}", auth=(config.DATAFORSEO_LOGIN, config.DATAFORSEO_PASSWORD), timeout=60)
    resp.raise_for_status()
    task = (resp.json().get("tasks") or [{}])[0]
    models = [{"model_name": r.get("model_name"), "web_search_supported": r.get("web_search_supported")}
              for r in task.get("result") or [] if r.get("model_name")]
    store.cache_put(key, path, {"models": models})
    return models


def pick_model(engine: str, refresh: bool = False) -> str:
    """DATAFORSEO_<ENGINE>_MODEL if set, else the preferred model DataForSEO lists today (with web search)."""
    configured = config.env(f"DATAFORSEO_{engine.upper()}_MODEL")
    if configured and not refresh:
        return configured
    try:
        if refresh:
            store.cache_delete(_key(f"{mode()}:{LLM_ENGINES[engine]}/models", {}))
        models = [m["model_name"] for m in llm_models(engine) if m.get("web_search_supported") is not False]
    except Exception as exc:  # noqa: BLE001
        log.info("Could not read %s models: %s", engine, exc)
        models = []
    for pattern in MODEL_PREFERENCE[engine]:
        hits = [m for m in models if re.search(pattern, m) and "preview" not in m]
        if hits:
            return sorted(hits, key=_version_key)[-1]
    return DEFAULT_MODELS[engine]


def llm_answer(engine: str, prompt: str) -> dict:
    """Ask ChatGPT or Gemini (with web search on, as a shopper would) and return text, cited sites,
    and the searches the model ran (fan-out queries)."""
    model = pick_model(engine)
    try:
        return _llm_answer(engine, prompt, model)
    except DataForSEOError as exc:
        if "model_name" not in str(exc) or mode() == "demo":
            raise
        better = pick_model(engine, refresh=True)
        if better == model:
            raise
        log.info("%s model %s rejected, retrying with %s", engine, model, better)
        return _llm_answer(engine, prompt, better)


def _llm_answer(engine: str, prompt: str, model: str) -> dict:
    task = {"user_prompt": prompt[:500], "model_name": model, "web_search": True, "max_output_tokens": 1200}
    if engine == "chatgpt":
        task["web_search_country_iso_code"] = config.env("DATAFORSEO_COUNTRY", "GB")
    res = call(f"{LLM_ENGINES[engine]}/live", task, ttl=LIVE_TTL)
    text, refs = [], []
    for it in res.get("items") or []:
        if it.get("type") not in (None, "message"):
            continue  # skip "reasoning" summaries
        for sec in it.get("sections") or []:
            if sec.get("type") not in (None, "text"):
                continue
            if sec.get("text"):
                text.append(sec["text"])
            for ann in sec.get("annotations") or []:
                link = real_link(ann.get("direct_url") or ann.get("url"))  # Gemini's url is a Google redirect
                if link:
                    refs.append({"domain": clean_domain(link), "url": link, "title": ann.get("title")})
    return {"text": "\n".join(text), "references": _dedupe(refs), "model": res.get("model_name") or model,
            "fan_out": [q for q in res.get("fan_out_queries") or [] if isinstance(q, str)][:8]}


def _dedupe(refs: list[dict]) -> list[dict]:
    seen, out = set(), []
    for r in refs:
        k = (r.get("domain"), r.get("url"))
        if r.get("domain") and k not in seen:
            seen.add(k)
            out.append(r)
    return out


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


# ---------- rank tracking (standard queue: post now, collect a few minutes later) ----------
# Labs rankings (ranked_keywords) are refreshed by DataForSEO only every few weeks, so they can't show
# whether a fix moved anything. Tracked keywords are checked on Google itself through the SERP API's
# standard queue: $0.0006 per 10 results (depth 30 = 3 pages = $0.0018 a keyword), results in ~5 minutes.
# https://dataforseo.com/apis/serp-api/serp-api-pricing , https://dataforseo.com/help-center/serp-api-cost-explained

SERP_PAGE_PRICE = 0.0006
RANK_DEPTH = int(config.env("RANK_DEPTH", "30"))
_NOT_READY = {40601, 40602}  # "Task Handed", "Task In Queue"


def rank_check_cost(n_keywords: int, depth: int = RANK_DEPTH) -> float:
    return round(n_keywords * SERP_PAGE_PRICE * -(-depth // 10), 6)


def find_rank(items: list[dict], domain: str) -> tuple[int | None, str | None]:
    """Your best organic position in a list of Google results. Matches on the result's own URL (the
    `domain` field can be wrong on some SERP features), and counts subdomains such as shop.example.com."""
    domain = clean_domain(domain)
    for it in sorted((i for i in items if i.get("type") == "organic"), key=lambda i: i.get("rank_group") or 999):
        d = clean_domain(it.get("url")) or clean_domain(it.get("domain"))
        if d and (d == domain or d.endswith("." + domain)):
            return it.get("rank_group"), it.get("url")
    return None, None


def post_rank_checks(keywords: list[str], depth: int = RANK_DEPTH) -> list[dict]:
    """Queue Google checks for these keywords. Returns [{keyword, task_id}] and, in demo mode, the
    finished `items` straight away. Raises BudgetExceeded if today's budget can't cover them."""
    m = mode()
    if m == "off":
        raise DataForSEOError("Search data is off (no DataForSEO login).")
    keywords = [k for k in dict.fromkeys(k.strip() for k in keywords) if k]
    if not keywords:
        return []
    if m == "demo":
        out = []
        for kw in keywords:
            body = _fixture("serp/google/organic/live/advanced", {"keyword": kw})
            res = (body["tasks"][0].get("result") or [{}])[0]
            out.append({"keyword": kw, "task_id": f"demo-{slug(kw)}", "items": res.get("items") or []})
        return out
    if m == "live" and store.spend_since(24) + rank_check_cost(len(keywords), depth) > daily_budget():
        raise BudgetExceeded("Today's search-data budget can't cover these rank checks; try again tomorrow.")
    base = "https://sandbox.dataforseo.com/v3" if m == "sandbox" else "https://api.dataforseo.com/v3"
    out: list[dict] = []
    for i in range(0, len(keywords), 100):  # up to 100 tasks per request
        batch = keywords[i:i + 100]
        payload = [{"keyword": kw, **location(), "device": "desktop", "depth": depth, "tag": kw[:250]} for kw in batch]
        resp = httpx.post(f"{base}/serp/google/organic/task_post", json=payload,
                          auth=(config.DATAFORSEO_LOGIN, config.DATAFORSEO_PASSWORD), timeout=60)
        resp.raise_for_status()
        body = resp.json()
        for t in body.get("tasks") or []:
            if m == "live":
                store.record_usage("dataforseo", "serp/google/organic/task_post", t.get("cost") or 0)
            kw = (t.get("data") or {}).get("tag") or (t.get("data") or {}).get("keyword")
            if t.get("status_code") == 20100 and t.get("id") and kw:  # 20100 = "Task Created"
                out.append({"keyword": kw, "task_id": t["id"]})
            else:
                log.info("Rank check not queued for %r: %s", kw, t.get("status_message"))
    return out


def get_rank_check(task_id: str) -> list[dict] | None:
    """The Google results for a queued check, or None while it is still waiting. Collecting is free."""
    m = mode()
    if m in ("off", "demo"):
        return None
    base = "https://sandbox.dataforseo.com/v3" if m == "sandbox" else "https://api.dataforseo.com/v3"
    resp = httpx.get(f"{base}/serp/google/organic/task_get/advanced/{task_id}",
                     auth=(config.DATAFORSEO_LOGIN, config.DATAFORSEO_PASSWORD), timeout=60)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    t = (resp.json().get("tasks") or [{}])[0]
    if t.get("status_code") in _NOT_READY:
        return None
    if t.get("status_code") == 40102:  # no results for this search
        return []
    if t.get("status_code") != 20000:
        raise DataForSEOError(f"DataForSEO: {t.get('status_message')} ({t.get('status_code')})")
    return ((t.get("result") or [{}])[0] or {}).get("items") or []
