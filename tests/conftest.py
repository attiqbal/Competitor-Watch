import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["ENABLE_SCHEDULER"] = "0"
os.environ["CRAWL_DELAY_SECONDS"] = "0"
os.environ["SEO_OUTSIDE_CHECKS"] = "0"  # no TLS handshakes, DNS or RDAP lookups to real hosts from tests
for key in ("RESEND_API_KEY", "ANTHROPIC_API_KEY", "DATAFORSEO_LOGIN", "DATAFORSEO_PASSWORD"):
    os.environ[key] = ""

from app import config, db  # noqa: E402

config.CRAWL_DELAY_SECONDS = 0
config.RESEND_API_KEY = ""
config.ANTHROPIC_API_KEY = ""
config.DATAFORSEO_LOGIN = ""


def product_html(name, price, currency="GBP", stock="InStock", title=None):
    return f"""<html><head><title>{title or name + ' – Shop'}</title>
<meta name="description" content="Buy {name}">
<script type="application/ld+json">
{{"@context":"https://schema.org","@type":"Product","name":"{name}",
 "offers":[{{"@type":"Offer","price":"{price}","priceCurrency":"{currency}","availability":"https://schema.org/{stock}"}}]}}
</script></head><body><h1>{name}</h1></body></html>"""


class FakeShop:
    """A tiny local 'Shopify-like' store whose pages tests can change."""

    def __init__(self, title="Acme Candles – Hand-poured soy candles"):
        self.pages = {}
        self.products = {}
        self.home_title = title
        shop = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body, ctype = shop.render(self.path)
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.end_headers()
                self.wfile.write(body.encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def set_product(self, handle, name, price, **kw):
        self.products[handle] = product_html(name, price, **kw)

    def render(self, path):
        if path == "/":
            return f"<html><head><title>{self.home_title}</title><meta name='description' content='Candles'></head><body><h1>Welcome</h1></body></html>", "text/html"
        if path == "/sitemap.xml":
            return (f'<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                    f"<sitemap><loc>{self.url}/sitemap_products_1.xml</loc></sitemap>"
                    f"<sitemap><loc>{self.url}/sitemap_pages_1.xml</loc></sitemap></sitemapindex>"), "application/xml"
        if path == "/sitemap_products_1.xml":
            locs = "".join(f"<url><loc>{self.url}/products/{h}</loc></url>" for h in self.products)
            return f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{locs}</urlset>', "application/xml"
        if path.startswith("/products/"):
            return self.products.get(path.split("/products/")[1]), "text/html"
        return None, "text/html"

    def close(self):
        self.server.shutdown()


@pytest.fixture
def shop():
    s = FakeShop()
    yield s
    s.close()


@pytest.fixture(autouse=True)
def fast_fetch(monkeypatch):
    """No real waiting between requests in tests, and no pacing or cached answers carried between tests."""
    from app import fetch

    monkeypatch.setattr(fetch, "BACKOFF_MIN", 0.0)
    monkeypatch.setattr(fetch, "MAX_RETRY_AFTER", 0.0)
    monkeypatch.setattr(fetch, "COOLDOWN_SECONDS", 0.0)
    fetch.clear_state()
    yield
    fetch.clear_state()


@pytest.fixture(autouse=True)
def fresh_db(tmp_path):
    from app import security

    config.DATABASE_PATH = str(tmp_path / "test.db")
    db.init()
    security.limiter.reset()
    yield


def sign_in(client, email="owner@shop.co.uk", next_path=""):
    """Sign in through the real email-link flow (test mode shows the link on screen)."""
    import re

    r = client.post("/login", data={"email": email, "next": next_path})
    link = re.search(r'href="(http[^"]+/auth\?t=[^"]+)"', r.text).group(1)
    return client.get(link.split("8000", 1)[-1], follow_redirects=False), link.split("8000", 1)[-1]
