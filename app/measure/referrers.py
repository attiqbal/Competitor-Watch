"""Which visits came from an AI assistant.

Matched on the referring domain first (what analytics tools record), then on utm_source, which ChatGPT adds to
links it shows (utm_source=chatgpt.com). Anything we can't place stays "not AI": we never guess.
Copilot inside Bing search, and Google's AI Overviews / AI Mode, send visits with bing.com / google.com as the
referrer, so they can't be told apart from ordinary search clicks here. The page says so.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

# Label -> domains (a visit matches the domain itself or any subdomain of it).
AI_SOURCES: dict[str, tuple[str, ...]] = {
    "ChatGPT": ("chatgpt.com", "chat.openai.com", "openai.com"),
    "Perplexity": ("perplexity.ai",),
    "Gemini": ("gemini.google.com", "bard.google.com"),
    "Copilot": ("copilot.microsoft.com", "copilot.cloud.microsoft"),
    "Claude": ("claude.ai",),
    "DeepSeek": ("chat.deepseek.com", "deepseek.com"),
    "Meta AI": ("meta.ai",),
    "Grok": ("grok.com",),
    "Mistral Le Chat": ("chat.mistral.ai",),
    "You.com": ("you.com",),
}

# Referrer *names* ShopifyQL sometimes gives instead of a domain.
_NAMES = {"chatgpt": "ChatGPT", "openai": "ChatGPT", "perplexity": "Perplexity", "gemini": "Gemini", "copilot": "Copilot",
          "claude": "Claude", "deepseek": "DeepSeek", "meta ai": "Meta AI", "grok": "Grok"}


def _host(value: str | None) -> str:
    v = (value or "").strip().lower()
    if not v:
        return ""
    if "://" not in v and not v.startswith("//"):
        v = "//" + v
    host = urlparse(v).hostname or ""
    return host[4:] if host.startswith("www.") else host


def from_domain(value: str | None) -> str | None:
    """'chatgpt.com', 'https://www.perplexity.ai/search?q=x' -> label. Android app ids ('com.openai.chatgpt') too."""
    raw = (value or "").strip().lower()
    if raw.startswith("com.openai."):
        return "ChatGPT"
    if raw.startswith("ai.perplexity."):
        return "Perplexity"
    host = _host(raw)
    if not host:
        return None
    for label, domains in AI_SOURCES.items():
        if any(host == d or host.endswith("." + d) for d in domains):
            return label
    return None


def from_name(name: str | None) -> str | None:
    n = (name or "").strip().lower()
    return _NAMES.get(n)


def from_utm(source: str | None) -> str | None:
    return from_domain(source) or from_name(source)


def from_url_params(url: str | None) -> str | None:
    """A landing page like /products/x?utm_source=chatgpt.com."""
    try:
        q = parse_qs(urlparse(url or "").query)
    except ValueError:
        return None
    return from_utm((q.get("utm_source") or [None])[0])


def classify(*, domain: str | None = None, name: str | None = None, url: str | None = None,
             utm_source: str | None = None, landing_page: str | None = None) -> str | None:
    """The AI assistant behind a visit, or None. Order: referrer domain, referrer URL, utm_source, landing-page utm, name."""
    return (from_domain(domain) or from_domain(url) or from_utm(utm_source) or from_url_params(landing_page)
            or from_name(name))
