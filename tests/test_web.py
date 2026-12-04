import re
import time

from fastapi.testclient import TestClient

from app.main import app


def test_full_flow(shop):
    shop.set_product("lavender", "Lavender Candle", "20.00")
    from tests.conftest import FakeShop
    rival = FakeShop(title="Rival Candles")
    rival.set_product("oud", "Oud Candle", "30.00")
    try:
        with TestClient(app) as client:
            assert "Analyse my site" in client.get("/").text
            r = client.post("/analyse", data={"url": shop.url, "competitors": rival.url}, follow_redirects=False)
            assert r.status_code == 303
            report_url = r.headers["location"]
            for _ in range(50):
                page = client.get(report_url).text
                if "You vs your competitors" in page or "didn't work" in page:
                    break
                time.sleep(0.2)
            assert "You vs your competitors" in page, page
            assert "£30" in page and "£20" in page

            r = client.post(report_url + "/watch", data={"email": "owner@shop.co.uk"})
            link = re.search(r'href="(http[^"]+/auth\?t=[^"]+)"', r.text).group(1)
            r = client.get(link.split("8000", 1)[-1] if "8000" in link else link)
            assert "What your competitors changed" in r.text
            assert "127.0.0.1" in r.text  # competitor added from the report

            r = client.post("/digest-now")
            assert "Your competitor digest" in r.text
    finally:
        rival.close()
