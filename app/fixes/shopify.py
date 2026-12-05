"""Talk to Shopify: connect a store (OAuth), keep its token fresh, read store data, write fixes.

Connecting uses the OAuth authorization code grant for apps that run outside the Shopify admin:
https://shopify.dev/docs/apps/build/authentication-authorization/authenticate-standalone-apps
We ask for an *expiring* offline token (expiring=1). Shopify requires that for every public app
created since April 2026: the access token lasts about an hour and the refresh token about 90 days.
https://shopify.dev/docs/apps/build/authentication-authorization/access-tokens

Every call goes through the GraphQL Admin API (REST is legacy for new public apps).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode

import httpx

from app import config

log = logging.getLogger(__name__)

SHOP_RE = re.compile(r"^[a-z0-9][a-z0-9-]*\.myshopify\.com$")
TIMEOUT = 30
TRANSPORT: httpx.BaseTransport | None = None  # tests swap in an httpx.MockTransport


def _client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT, transport=TRANSPORT)


class ShopifyError(RuntimeError):
    """Shopify refused or failed a request. `user_errors` holds Shopify's own field errors."""

    def __init__(self, message: str, user_errors: list[dict] | None = None, status: int | None = None):
        super().__init__(message)
        self.user_errors = user_errors or []
        self.status = status


class NeedsReconnect(ShopifyError):
    """The token can't be used or refreshed (app uninstalled, refresh token expired): connect again."""


def enabled() -> bool:
    return bool(config.SHOPIFY_API_KEY and config.SHOPIFY_API_SECRET)


def clean_shop(value: str) -> str | None:
    """'My Store', 'my-store', 'https://my-store.myshopify.com/admin' -> 'my-store.myshopify.com'.
    Returns None for anything that isn't a myshopify.com address (custom domains can't be used here)."""
    v = (value or "").strip().lower()
    v = re.sub(r"^https?://", "", v).split("/")[0].split("?")[0]
    if v and "." not in v:
        v = f"{v}.myshopify.com"
    return v if SHOP_RE.match(v) else None


# ---------------- OAuth ----------------

def new_state() -> str:
    return secrets.token_urlsafe(24)


def redirect_uri() -> str:
    return f"{config.APP_URL}/shopify/callback"


def install_url(shop: str, state: str) -> str:
    """Where to send the owner so Shopify shows the permissions screen. No grant_options[]=per-user,
    so the token we get is an offline (app) token that background jobs can use."""
    q = urlencode({
        "client_id": config.SHOPIFY_API_KEY,
        "scope": config.SHOPIFY_SCOPES,
        "redirect_uri": redirect_uri(),
        "state": state,
    })
    return f"https://{shop}/admin/oauth/authorize?{q}"


def valid_callback_hmac(params: dict[str, str]) -> bool:
    """Shopify signs the callback query: hex HMAC-SHA256 of the other params, sorted, joined with &."""
    given = params.get("hmac") or ""
    message = "&".join(f"{k}={v}" for k, v in sorted(params.items()) if k not in ("hmac", "signature"))
    digest = hmac.new(config.SHOPIFY_API_SECRET.encode(), message.encode(), hashlib.sha256).hexdigest()
    return bool(given) and hmac.compare_digest(digest, given)


def valid_webhook_hmac(body: bytes, header: str | None) -> bool:
    """Webhooks carry X-Shopify-Hmac-Sha256: base64 HMAC-SHA256 of the raw body."""
    if not header or not config.SHOPIFY_API_SECRET:
        return False
    digest = base64.b64encode(hmac.new(config.SHOPIFY_API_SECRET.encode(), body, hashlib.sha256).digest()).decode()
    return hmac.compare_digest(digest, header)


def _token_fields(data: dict) -> dict:
    now = datetime.now(timezone.utc)

    def at(seconds):
        return (now + timedelta(seconds=int(seconds))).isoformat(timespec="seconds") if seconds else None

    return {
        "access_token": data["access_token"],
        "access_expires_at": at(data.get("expires_in")),
        "refresh_token": data.get("refresh_token"),
        "refresh_expires_at": at(data.get("refresh_token_expires_in")),
        "scopes": data.get("scope", ""),
    }


def exchange_code(shop: str, code: str, client: httpx.Client | None = None) -> dict:
    """Swap the callback's code for an expiring offline token (+ refresh token)."""
    c = client or _client()
    try:
        r = c.post(f"https://{shop}/admin/oauth/access_token", data={
            "client_id": config.SHOPIFY_API_KEY, "client_secret": config.SHOPIFY_API_SECRET,
            "code": code, "expiring": "1",
        })
    finally:
        if client is None:
            c.close()
    if r.status_code != 200:
        raise ShopifyError(f"Shopify didn't give us a token (HTTP {r.status_code}).", status=r.status_code)
    return _token_fields(r.json())


def refresh(shop: str, refresh_token: str, client: httpx.Client | None = None) -> dict:
    """Get a new access token (and a new refresh token) before the old one runs out."""
    c = client or _client()
    try:
        r = c.post(f"https://{shop}/admin/oauth/access_token", data={
            "client_id": config.SHOPIFY_API_KEY, "client_secret": config.SHOPIFY_API_SECRET,
            "grant_type": "refresh_token", "refresh_token": refresh_token,
        })
    finally:
        if client is None:
            c.close()
    if r.status_code in (400, 401, 403):
        raise NeedsReconnect("Your Shopify connection has expired. Please connect the store again.", status=r.status_code)
    if r.status_code != 200:
        raise ShopifyError(f"Couldn't refresh the Shopify token (HTTP {r.status_code}).", status=r.status_code)
    return _token_fields(r.json())


def token_expired(expires_at: str | None, margin_seconds: int = 120) -> bool:
    if not expires_at:
        return False  # a non-expiring token (stores connected before expiring tokens) never runs out
    return datetime.fromisoformat(expires_at) <= datetime.now(timezone.utc) + timedelta(seconds=margin_seconds)


# ---------------- GraphQL ----------------

class Admin:
    """A small GraphQL Admin API client for one store. Waits and retries when Shopify throttles."""

    def __init__(self, shop: str, token: str, client: httpx.Client | None = None, sleep=time.sleep):
        self.shop = shop
        self.url = f"https://{shop}/admin/api/{config.SHOPIFY_API_VERSION}/graphql.json"
        self._client = client or _client()
        self._own = client is None
        self._token = token
        self._sleep = sleep

    def close(self):
        if self._own:
            self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def run(self, query: str, variables: dict | None = None, attempts: int = 4) -> dict:
        for attempt in range(attempts):
            r = self._client.post(self.url, json={"query": query, "variables": variables or {}},
                                  headers={"X-Shopify-Access-Token": self._token, "Content-Type": "application/json"})
            if r.status_code == 401:
                raise NeedsReconnect("Shopify no longer accepts our access (the app may have been removed).", status=401)
            if r.status_code == 402:
                raise ShopifyError("This Shopify store is frozen or unpaid, so it can't be changed.", status=402)
            if r.status_code == 403:
                raise NeedsReconnect("Our Shopify access is missing a permission. Please connect the store again.", status=403)
            if r.status_code == 429 or r.status_code >= 500:
                self._sleep(min(2 ** attempt, 8))
                continue
            body = r.json()
            errors = body.get("errors") or []
            if any((e.get("extensions") or {}).get("code") == "THROTTLED" for e in errors):
                self._sleep(_throttle_wait(body))
                continue
            if errors:
                raise ShopifyError("; ".join(e.get("message", "GraphQL error") for e in errors)[:500])
            return body.get("data") or {}
        raise ShopifyError("Shopify kept asking us to slow down. Please try again in a minute.")

    def mutate(self, query: str, variables: dict, payload_key: str) -> dict:
        data = self.run(query, variables)
        payload = data.get(payload_key) or {}
        errs = payload.get("userErrors") or []
        if errs:
            raise ShopifyError("; ".join(e.get("message", "") for e in errs)[:500], user_errors=errs)
        return payload


def _throttle_wait(body: dict) -> float:
    cost = (body.get("extensions") or {}).get("cost") or {}
    status = cost.get("throttleStatus") or {}
    need = cost.get("requestedQueryCost") or 100
    have = status.get("currentlyAvailable") or 0
    rate = status.get("restoreRate") or 50
    return max(1.0, min(10.0, (need - have) / rate))


# ---------------- reads ----------------

SHOP_QUERY = """
query ShopForFixes {
  shop {
    id name myshopifyDomain currencyCode
    primaryDomain { url }
    titleTag: metafield(namespace: "global", key: "title_tag") { value }
    descriptionTag: metafield(namespace: "global", key: "description_tag") { value }
  }
}"""

PRODUCTS_QUERY = """
query ProductsForFixes($cursor: String) {
  products(first: 50, after: $cursor, query: "status:active", sortKey: UPDATED_AT, reverse: true) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id title handle vendor productType onlineStoreUrl
      description(truncateAt: 600)
      seo { title description }
      priceRangeV2 { minVariantPrice { amount currencyCode } maxVariantPrice { amount currencyCode } }
      media(first: 20) { nodes { ... on MediaImage { id alt image { url } } } }
    }
  }
}"""

COLLECTIONS_QUERY = """
query CollectionsForFixes($cursor: String) {
  collections(first: 50, after: $cursor, sortKey: UPDATED_AT, reverse: true) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id title handle descriptionHtml
      description(truncateAt: 600)
      seo { title description }
      productsCount { count }
      products(first: 12) { nodes { title vendor productType } }
    }
  }
}"""

# The live values of whatever one fix writes to, read just before applying or undoing it.
NODE_QUERY = """
query FixTarget($id: ID!) {
  node(id: $id) {
    id
    ... on Product { seo { title description } }
    ... on Collection { descriptionHtml seo { title description } }
    ... on MediaImage { alt }
  }
}"""


def _pages(admin: Admin, query: str, key: str, limit: int) -> list[dict]:
    out, cursor = [], None
    while len(out) < limit:
        data = admin.run(query, {"cursor": cursor})[key]
        out.extend(data["nodes"])
        if not data["pageInfo"]["hasNextPage"]:
            break
        cursor = data["pageInfo"]["endCursor"]
    return out[:limit]


def read_shop(admin: Admin) -> dict:
    return admin.run(SHOP_QUERY)["shop"]


def read_products(admin: Admin, limit: int = 250) -> list[dict]:
    return _pages(admin, PRODUCTS_QUERY, "products", limit)


def read_collections(admin: Admin, limit: int = 100) -> list[dict]:
    return [c for c in _pages(admin, COLLECTIONS_QUERY, "collections", limit) if c.get("handle") != "frontpage"]


def read_node(admin: Admin, gid: str) -> dict | None:
    return admin.run(NODE_QUERY, {"id": gid}).get("node")


# ---------------- writes ----------------

PRODUCT_SEO = """
mutation FixProductSeo($product: ProductUpdateInput!) {
  productUpdate(product: $product) { product { id } userErrors { field message } }
}"""

COLLECTION_UPDATE = """
mutation FixCollection($collection: CollectionUpdateInput!) {
  collectionUpdate(collection: $collection) { collection { id } userErrors { field message } }
}"""

FILE_ALT = """
mutation FixImageAlt($files: [FileUpdateInput!]!) {
  fileUpdate(files: $files) { files { id } userErrors { field message code } }
}"""

SHOP_META_SET = """
mutation FixHomeSeo($metafields: [MetafieldsSetInput!]!) {
  metafieldsSet(metafields: $metafields) { metafields { id } userErrors { field message code } }
}"""

SHOP_META_DELETE = """
mutation UndoHomeSeo($metafields: [MetafieldIdentifierInput!]!) {
  metafieldsDelete(metafields: $metafields) { deletedMetafields { key } userErrors { field message } }
}"""


def set_product_seo(admin: Admin, gid: str, title: str | None, description: str | None) -> None:
    seo = {k: v for k, v in (("title", title), ("description", description)) if v is not None}
    admin.mutate(PRODUCT_SEO, {"product": {"id": gid, "seo": seo}}, "productUpdate")


def update_collection(admin: Admin, gid: str, *, title: str | None = None, description: str | None = None,
                      description_html: str | None = None) -> None:
    fields: dict[str, Any] = {"id": gid}
    seo = {k: v for k, v in (("title", title), ("description", description)) if v is not None}
    if seo:
        fields["seo"] = seo
    if description_html is not None:
        fields["descriptionHtml"] = description_html
    admin.mutate(COLLECTION_UPDATE, {"collection": fields}, "collectionUpdate")


def set_image_alt(admin: Admin, media_gid: str, alt: str) -> None:
    admin.mutate(FILE_ALT, {"files": [{"id": media_gid, "alt": alt}]}, "fileUpdate")


def set_home_seo(admin: Admin, shop_gid: str, title: str | None, description: str | None) -> None:
    """The home page's search title and description live in shop metafields global.title_tag and
    global.description_tag (Online Store > Preferences). An empty value removes our metafield, so
    the theme goes back to its own default."""
    sets, deletes = [], []
    for key, value in (("title_tag", title), ("description_tag", description)):
        if value is None:
            continue
        if value:
            sets.append({"ownerId": shop_gid, "namespace": "global", "key": key, "type": "single_line_text_field", "value": value})
        else:
            deletes.append({"ownerId": shop_gid, "namespace": "global", "key": key})
    if sets:
        admin.mutate(SHOP_META_SET, {"metafields": sets}, "metafieldsSet")
    if deletes:
        admin.mutate(SHOP_META_DELETE, {"metafields": deletes}, "metafieldsDelete")


def embed_activation_url(shop: str, template: str = "product") -> str:
    """Opens the theme editor with our app embed switched on, ready for the owner to press Save.
    https://shopify.dev/docs/apps/build/online-store/theme-app-extensions/configuration#app-embed-block-deep-linking"""
    q = urlencode({"context": "apps", "template": template,
                   "activateAppId": f"{config.SHOPIFY_API_KEY}/{config.SHOPIFY_EMBED_HANDLE}"})
    return f"https://{shop}/admin/themes/current/editor?{q}"
