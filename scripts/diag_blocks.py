"""Why do Shopify stores refuse the app's crawler but not curl? Run from the cw-run folder:

    .venv/bin/python scripts/diag_blocks.py            # no paid calls
    .venv/bin/python scripts/diag_blocks.py --dfs      # also one DataForSEO On-Page call per site (~$0.0003 each)

Prints one line per request: client, url, status, and the response headers that say who answered.
Never prints credentials.
"""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, ".")
import httpx  # noqa: E402

from app import config  # noqa: E402

UA = config.USER_AGENT
GAP = 6.0
SITES = {
    "teamsupply": ("https://teamsupply.uk", ["head-evo-extreme-2025-padel-racket"]),
    "waves": ("https://www.wavesstudios.com", ["essential-cropped-hoodie", "cross-front-sports-bra"]),
}
KEEP = ("server", "retry-after", "x-shopify-stage", "x-sorting-hat-shopid", "cf-ray", "cf-mitigated",
        "x-request-id", "content-type", "x-shopid", "x-robots-tag")


def line(client, url, status, headers=None, body=""):
    h = {k: v for k, v in (headers or {}).items() if k.lower() in KEEP}
    snippet = " ".join(body[:160].split()) if status and status >= 400 else ""
    print(f"{client:<28} {status}  {url}\n    {json.dumps(h)}" + (f"\n    body: {snippet}" if snippet else ""), flush=True)
    time.sleep(GAP)


def curl(url, ua=UA, client="curl"):
    out = subprocess.run(["curl", "-s", "-D", "-", "-o", "/tmp/diag_body", "-A", ua, "-m", "20", url],
                         capture_output=True, text=True).stdout
    lines = out.strip().splitlines()
    status = int(lines[0].split()[1]) if lines and len(lines[0].split()) > 1 else 0
    headers = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    try:
        body = open("/tmp/diag_body", errors="replace").read()
    except OSError:
        body = ""
    line(client, url, status, headers, body)
    return status


def hx(url, client="httpx app headers", headers=None, c=None):
    hdrs = headers or {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                       "Accept-Language": "en-GB,en;q=0.8"}
    try:
        r = (c or httpx).get(url, headers=hdrs, follow_redirects=True, timeout=20)
        line(client, url, r.status_code, dict(r.headers), r.text)
        return r.status_code
    except Exception as e:  # noqa: BLE001
        print(f"{client:<28} ERROR {e}  {url}", flush=True)
        return 0


def ul(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            line("urllib", url, r.status, dict(r.headers))
    except urllib.error.HTTPError as e:
        line("urllib", url, e.code, dict(e.headers), e.read().decode(errors="replace"))


def dfs_instant(url):
    """DataForSEO On-Page instant_pages: their crawler fetches the page. Prints status and what it found."""
    r = httpx.post("https://api.dataforseo.com/v3/on_page/instant_pages",
                   json=[{"url": url, "enable_javascript": False}],
                   auth=(config.DATAFORSEO_LOGIN, config.DATAFORSEO_PASSWORD), timeout=120)
    body = r.json()
    t = (body.get("tasks") or [{}])[0]
    res = ((t.get("result") or [{}])[0] or {})
    item = (res.get("items") or [{}])[0] or {}
    meta = item.get("meta") or {}
    print(f"dataforseo instant_pages    task={t.get('status_code')} {t.get('status_message')} cost={t.get('cost')}\n"
          f"    page status={item.get('status_code')} title={meta.get('title')!r} h1={(meta.get('htags') or {}).get('h1')}",
          flush=True)


def main():
    print("User-Agent:", UA, "\nhttpx", httpx.__version__, flush=True)
    for name, (base, handles) in SITES.items():
        print(f"\n===== {name} =====", flush=True)
        p = f"{base}/products/{handles[0]}"
        hx(base + "/robots.txt", "httpx robots")
        # Same page, different clients, one at a time with a pause between each.
        curl(p)
        hx(p)
        hx(p, "httpx UA only, Accept */*", {"User-Agent": UA, "Accept": "*/*"})
        ul(p)
        curl(p, ua="curl/8.7.1", client="curl default UA")
        hx(p, "httpx no UA override", {"Accept": "*/*"})
        # Shopify's public JSON for one product, and the sitemap
        hx(p + ".js", "httpx product .js")
        hx(p + ".json", "httpx product .json")
        hx(base + "/sitemap.xml", "httpx sitemap")
        # Session: home then product with cookies kept (like a browser would)
        with httpx.Client(headers={"User-Agent": UA}, follow_redirects=True, timeout=20) as c:
            hx(base + "/", "httpx client home", {"User-Agent": UA}, c)
            hx(p, "httpx client product", {"User-Agent": UA}, c)
            print("    cookies:", sorted(c.cookies.keys()), flush=True)
        for h in handles[1:]:
            curl(f"{base}/products/{h}", client="curl 2nd product")
        if "--dfs" in sys.argv and config.DATAFORSEO_LOGIN:
            dfs_instant(p)


if __name__ == "__main__":
    main()
