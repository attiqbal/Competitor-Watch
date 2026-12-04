"""Second block diagnostic: which difference between httpx and urllib makes Shopify answer 429?
Waits 65s between httpx attempts so one 429 can't carry over to the next (Shopify asks for 60s).

    .venv/bin/python scripts/diag_blocks2.py          # ~12 minutes, no paid calls
    .venv/bin/python scripts/diag_blocks2.py --dfs    # also DataForSEO instant page + raw HTML (~$0.0003)
"""
import ssl
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, ".")
import httpx  # noqa: E402

from app import config  # noqa: E402

UA = config.USER_AGENT
URL = "https://teamsupply.uk/products/head-evo-extreme-2025-padel-racket"
PAUSE = 65


def show(name, status, extra=""):
    print(f"{time.strftime('%H:%M:%S')} {name:<52} {status} {extra}", flush=True)


def hx(name, headers, **client_kw):
    try:
        with httpx.Client(follow_redirects=True, timeout=20, **client_kw) as c:
            req = c.build_request("GET", URL, headers=headers)
            sent = dict(req.headers)
            r = c.send(req)
            show(name, r.status_code, r.text[:40].replace("\n", " ") if r.status_code == 429 else "")
            print("      sent:", sent, flush=True)
    except Exception as e:  # noqa: BLE001
        show(name, "ERROR", str(e))
    time.sleep(PAUSE)


def ul(name, headers):
    req = urllib.request.Request(URL, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            show(name, r.status)
    except urllib.error.HTTPError as e:
        show(name, e.code)
    time.sleep(PAUSE)


def main():
    print("httpx", httpx.__version__, "| UA:", UA, flush=True)
    ul("urllib, UA only (control)", {"User-Agent": UA})
    hx("httpx, urllib-identical headers", {"User-Agent": UA, "Accept-Encoding": "identity", "Connection": "close"})
    hx("httpx, default ssl context, normal headers", {"User-Agent": UA}, verify=ssl.create_default_context())
    hx("httpx, default ssl ctx + urllib headers", {"User-Agent": UA, "Accept-Encoding": "identity", "Connection": "close"},
       verify=ssl.create_default_context())
    ul("urllib, httpx-style headers", {"User-Agent": UA, "Accept": "*/*", "Accept-Encoding": "gzip, deflate",
                                       "Connection": "keep-alive"})
    hx("httpx, normal (repeat, expect 429)", {"User-Agent": UA})
    ul("urllib, UA only (control again)", {"User-Agent": UA})
    if "--dfs" in sys.argv and config.DATAFORSEO_LOGIN:
        from app.crawler import parse_page
        auth = (config.DATAFORSEO_LOGIN, config.DATAFORSEO_PASSWORD)
        for url in (URL, "https://www.wavesstudios.com/products/cross-front-sports-bra"):
            b = httpx.post("https://api.dataforseo.com/v3/on_page/instant_pages", auth=auth, timeout=120,
                           json=[{"url": url, "store_raw_html": True, "accept_language": "en-GB"}]).json()
            t = b["tasks"][0]
            print("instant_pages", t["status_code"], t["status_message"], "cost", t.get("cost"), "id", t.get("id"), flush=True)
            r = httpx.post("https://api.dataforseo.com/v3/on_page/raw_html", auth=auth, timeout=120,
                           json=[{"id": t["id"]}]).json()
            rt = r["tasks"][0]
            items = ((rt.get("result") or [{}])[0] or {}).get("items") or {}
            items = items[0] if isinstance(items, list) and items else items
            html = (items or {}).get("html") or ""
            print("raw_html", rt["status_code"], rt["status_message"], "cost", rt.get("cost"), "html chars", len(html), flush=True)
            if html:
                snap = parse_page(html, url, "product")
                print("   parsed:", {k: snap.get(k) for k in ("title", "name", "price", "currency", "availability", "price_source")}, flush=True)


if __name__ == "__main__":
    main()
