"""Compare how teamsupply.uk answers different HTTP clients for one product page."""
import subprocess
import sys
import time
sys.path.insert(0, ".")
import httpx
from app import config
URL = "https://teamsupply.uk/products/head-evo-extreme-2025-padel-racket"
UA = config.USER_AGENT
def show(name, fn):
    try:
        r = fn()
        print(f"{name:<45} {r.status_code}  server={r.headers.get('server')} retry-after={r.headers.get('retry-after')} http={r.http_version}", flush=True)
    except Exception as e:
        print(f"{name:<45} ERROR {e}", flush=True)
    time.sleep(8)
print("curl:", subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code} %{http_version}", "-A", UA, URL], capture_output=True, text=True).stdout, flush=True)
time.sleep(8)
show("httpx, app headers", lambda: httpx.get(URL, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8", "Accept-Language": "en-GB,en;q=0.8"}, follow_redirects=True, timeout=20))
show("httpx, curl-like headers (Accept */*)", lambda: httpx.get(URL, headers={"User-Agent": UA, "Accept": "*/*"}, follow_redirects=True, timeout=20))
show("httpx, no Accept-Encoding br/zstd", lambda: httpx.get(URL, headers={"User-Agent": UA, "Accept": "*/*", "Accept-Encoding": "gzip, deflate"}, follow_redirects=True, timeout=20))
with httpx.Client(headers={"User-Agent": UA}, follow_redirects=True, timeout=20) as c:
    show("httpx Client, home then product (cookies kept)", lambda: (c.get("https://teamsupply.uk/"), time.sleep(3), c.get(URL))[2])
show("httpx, browser UA", lambda: httpx.get(URL, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"}, follow_redirects=True, timeout=20))
print("curl again:", subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "-A", UA, URL], capture_output=True, text=True).stdout, flush=True)
