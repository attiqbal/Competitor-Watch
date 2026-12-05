"""Site-wide checks that need their own requests: TLS certificate and protocol, HTTP/2, www/non-www,
a made-up URL (does the site answer 404?), robots.txt and sitemap validity, e-mail DNS records, domain age.

Every check records whether it could be measured. A check that couldn't run returns None for its fact and
is listed as "not measured" in the audit's coverage; it is never counted as a pass.
"""

from __future__ import annotations

import logging
import re
import secrets
import socket
import ssl
import warnings
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from app.seo.rules import CRITICAL, Finding, TIP, WARNING

log = logging.getLogger(__name__)
SECOND_LEVEL = {"co", "org", "ac", "gov", "com", "net", "ltd", "plc", "me", "nhs", "sch", "edu"}
ROBOTS_DIRECTIVES = {"user-agent", "disallow", "allow", "sitemap", "crawl-delay", "host", "clean-param", "content-signal"}


def registrable(host: str) -> str:
    parts = host.lower().strip(".").removeprefix("www.").split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in SECOND_LEVEL:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


# ---------------- TLS and HTTP/2 ----------------

def tls_info(host: str, port: int = 443, timeout: float = 10) -> dict | None:
    """{days_left, protocol, http2, issuer, valid} for the site's certificate, or None if we couldn't connect."""
    ctx = ssl.create_default_context()
    ctx.set_alpn_protocols(["h2", "http/1.1"])
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as s:
                cert = s.getpeercert()
                not_after = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
                issuer = dict(x[0] for x in cert.get("issuer", ())).get("organizationName")
                return {"valid": True, "days_left": (not_after - datetime.now(timezone.utc)).days, "protocol": s.version(),
                        "http2": s.selected_alpn_protocol() == "h2", "issuer": issuer}
    except ssl.SSLCertVerificationError as exc:
        return {"valid": False, "error": str(exc.verify_message or exc)[:120], "days_left": None, "protocol": None, "http2": None}
    except (OSError, ValueError) as exc:
        log.info("TLS check failed for %s: %s", host, exc)
        return None


def old_tls_accepted(host: str, port: int = 443, timeout: float = 8) -> bool | None:
    """Does the server still accept TLS 1.0 or 1.1 (Semrush: 'old security protocol')? None if this machine can't test it."""
    for version in (ssl.TLSVersion.TLSv1, ssl.TLSVersion.TLSv1_1):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                ctx.minimum_version = version
                ctx.maximum_version = version
            ctx.set_ciphers("ALL:@SECLEVEL=0")
        except (ValueError, ssl.SSLError):
            return None  # this OpenSSL build can't even offer old TLS, so we can't tell
        try:
            with socket.create_connection((host, port), timeout=timeout) as sock:
                with ctx.wrap_socket(sock, server_hostname=host):
                    return True
        except ssl.SSLError:
            continue
        except OSError:
            return None
    return False


# ---------------- requests through the audit's client ----------------

def www_resolve(site, base: str) -> dict | None:
    """Does the other host name (www vs bare) redirect to the main one? {"other": url, "status": code, "redirects": bool}."""
    p = urlparse(base)
    host = p.netloc
    other = host[4:] if host.startswith("www.") else "www." + host
    url = f"{p.scheme}://{other}/"
    try:
        r = site._raw("GET", url, follow_redirects=False)
    except httpx.HTTPError:
        return {"other": url, "status": None, "redirects": None}  # the other name doesn't resolve: fine
    loc_host = urlparse(r.headers.get("location", "")).netloc.lower()
    return {"other": url, "status": r.status_code,
            "redirects": r.status_code in (301, 308, 302, 307) and loc_host == host.lower()}


def soft_404_probe(site, base: str) -> int | None:
    """Status of a made-up address. 200 means missing pages look 'fine' to Google (soft 404s)."""
    try:
        r = site._raw("GET", f"{base}/this-page-should-not-exist-{secrets.token_hex(4)}", follow_redirects=True)
        return r.status_code
    except httpx.HTTPError:
        return None


def robots_problems(text: str) -> list[str]:
    out = []
    groups = False
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if ":" not in line:
            out.append(f"line {n}: '{line[:40]}' isn't a directive")
            continue
        key = line.split(":", 1)[0].strip().lower()
        if key not in ROBOTS_DIRECTIVES:
            out.append(f"line {n}: unknown directive '{key[:30]}'")
        if key == "user-agent":
            groups = True
        elif key in ("disallow", "allow") and not groups:
            out.append(f"line {n}: {key} before any User-agent line (ignored by Google)")
    return out[:5]


def sitemap_problems(site, sitemaps: list[str], base: str) -> dict:
    """XML errors, http URLs on an https site, files over Google's limits."""
    out = {"errors": [], "http_urls": 0, "too_big": []}
    for sm in sitemaps[:10]:
        try:
            r = site.get(sm)
        except httpx.HTTPError:
            continue
        if r.status_code != 200:
            out["errors"].append(f"{sm} answers HTTP {r.status_code}")
            continue
        body = r.content
        if len(body) > 50 * 1024 * 1024:
            out["too_big"].append(sm)
        try:
            root = ET.fromstring(body)
        except ET.ParseError as exc:
            out["errors"].append(f"{sm}: not valid XML ({str(exc)[:60]})")
            continue
        locs = [el.text.strip() for el in root.iter() if el.tag.endswith("loc") and el.text]
        if len(locs) > 50_000:
            out["too_big"].append(sm)
        if base.startswith("https://"):
            out["http_urls"] += sum(1 for u in locs if u.startswith("http://"))
    return out


# ---------------- outside services (free, no key) ----------------

def _doh(name: str, rtype: str = "TXT") -> list[str] | None:
    try:
        r = httpx.get("https://cloudflare-dns.com/dns-query", params={"name": name, "type": rtype},
                      headers={"accept": "application/dns-json"}, timeout=8)
        r.raise_for_status()
        return [a.get("data", "").strip('"') for a in r.json().get("Answer") or []]
    except Exception as exc:  # noqa: BLE001
        log.info("DNS lookup failed for %s: %s", name, exc)
        return None


def email_dns(domain: str) -> dict | None:
    txt = _doh(domain)
    dmarc = _doh("_dmarc." + domain)
    if txt is None or dmarc is None:
        return None
    return {"spf": any(t.lower().startswith("v=spf1") for t in txt), "dmarc": any(t.lower().startswith("v=dmarc1") for t in dmarc)}


def domain_age(domain: str) -> dict | None:
    """Registration date from RDAP (the registries' public WHOIS replacement). {registered, months}."""
    try:
        r = httpx.get(f"https://rdap.org/domain/{domain}", timeout=12, follow_redirects=True,
                      headers={"accept": "application/rdap+json"})
        r.raise_for_status()
        for ev in r.json().get("events") or []:
            if ev.get("eventAction") == "registration" and ev.get("eventDate"):
                when = datetime.fromisoformat(ev["eventDate"].replace("Z", "+00:00"))
                months = (datetime.now(timezone.utc) - when).days // 30
                return {"registered": when.date().isoformat(), "months": months}
    except Exception as exc:  # noqa: BLE001
        log.info("RDAP lookup failed for %s: %s", domain, exc)
    return None


# ---------------- run and judge ----------------

def gather(site, home_url: str, *, network: bool | None = None) -> dict:
    """Run every site-wide check. Values are None when a check couldn't run.
    network=False (or SEO_OUTSIDE_CHECKS=0) skips the checks that go outside the site's own HTTP: TLS handshakes,
    DNS-over-HTTPS and RDAP. Tests turn them off."""
    if network is None:
        from app import config
        network = config.env("SEO_OUTSIDE_CHECKS", "1") != "0"
    base = site.base
    host = urlparse(base).hostname or ""
    facts: dict = {"base": base}
    https = base.startswith("https://")
    facts["tls"] = tls_info(host) if https and network else None
    facts["old_tls"] = old_tls_accepted(host) if https and network else None
    facts["www"] = www_resolve(site, base) if not re.match(r"^[\d.]+$|^localhost$", host) else None
    facts["soft404_status"] = soft_404_probe(site, base)
    robots_text = None
    try:
        r = site.get(base + "/robots.txt")
        if r.status_code == 200 and "<html" not in r.text[:500].lower():
            robots_text = r.text
    except httpx.HTTPError:
        pass
    facts["robots_problems"] = robots_problems(robots_text) if robots_text is not None else None
    facts["sitemap_in_robots"] = bool(site.robots_sitemaps) if robots_text is not None else None
    smaps = list(dict.fromkeys(site.robots_sitemaps + [base + "/sitemap.xml"]))
    facts["sitemap"] = sitemap_problems(site, smaps, base)
    dom = registrable(host)
    facts["email_dns"] = email_dns(dom) if network and "." in dom and not re.match(r"^[\d.]+$", host) else None
    facts["domain_age"] = domain_age(dom) if network and "." in dom and not re.match(r"^[\d.]+$", host) else None
    return facts


def findings(facts: dict) -> list[Finding]:
    out: list[Finding] = []
    tls = facts.get("tls")
    if tls:
        if not tls.get("valid"):
            out.append(Finding("SEC-04", CRITICAL, "Security certificate is invalid",
                               f"Browsers show a warning before your site: {tls.get('error')}.",
                               "Renew or reissue the certificate for every host name the site uses."))
        elif tls["days_left"] is not None and tls["days_left"] < 14:
            out.append(Finding("SEC-04", CRITICAL if tls["days_left"] < 0 else WARNING,
                               "Security certificate has expired" if tls["days_left"] < 0 else f"Security certificate expires in {tls['days_left']} days",
                               "When it lapses browsers block the site with a full-page warning.",
                               "Renew it now, or turn on auto-renewal at your host or CDN."))
        if tls.get("protocol") in ("TLSv1", "TLSv1.1"):
            out.append(Finding("SEC-05", WARNING, f"Old security protocol in use ({tls['protocol']})",
                               "Modern browsers refuse TLS 1.0 and 1.1.", "Enable TLS 1.2 and 1.3 at your server or CDN."))
        if tls.get("http2") is False:
            out.append(Finding("TEC-21", TIP, "Server doesn't use HTTP/2",
                               "HTTP/2 loads the many files on a page in parallel over one connection, which is faster.",
                               "Turn on HTTP/2 (or HTTP/3) at your host or CDN; Cloudflare and Shopify have it on by default."))
    if facts.get("old_tls"):
        out.append(Finding("SEC-05", TIP, "Server still accepts TLS 1.0/1.1",
                           "Old protocols have known weaknesses; Semrush and SSL Labs flag them.",
                           "Set the minimum TLS version to 1.2 at your server or CDN (Cloudflare: SSL/TLS > Edge Certificates)."))
    www = facts.get("www")
    if www and www.get("status") == 200 and www.get("redirects") is False:
        out.append(Finding("IDX-15", WARNING, "Both www and non-www versions load",
                           f"{www['other']} shows the site instead of redirecting, so Google can see two copies of every page.",
                           "301-redirect the other host name to your main one.",
                           "Shopify: Settings > Domains > set your primary domain and turn on 'Redirect all traffic to this domain'."))
    s404 = facts.get("soft404_status")
    if s404 == 200:
        out.append(Finding("IDX-16", WARNING, "Missing pages return 'OK' (soft 404s)",
                           "A made-up address on your site answered HTTP 200 instead of 404, so Google can index error pages "
                           "and waste crawl budget on them.",
                           "Make your 'not found' page return a real 404 status."))
    rp = facts.get("robots_problems")
    if rp:
        out.append(Finding("IDX-17", WARNING, "robots.txt has format errors",
                           "Google ignores lines it can't read, which can unblock or block more than you meant: " + "; ".join(rp),
                           "Fix the listed lines (each line is 'Directive: value', groups start with User-agent)."))
    if facts.get("sitemap_in_robots") is False:
        out.append(Finding("IDX-17", TIP, "robots.txt doesn't point to your sitemap",
                           "A 'Sitemap:' line lets every search engine find your sitemap without being told.",
                           "Add 'Sitemap: https://yoursite/sitemap.xml' to robots.txt."))
    sm = facts.get("sitemap") or {}
    if sm.get("errors"):
        out.append(Finding("IDX-18", WARNING, "Sitemap has errors", "; ".join(sm["errors"][:3]),
                           "Fix the sitemap file so it is valid XML and answers HTTP 200."))
    if sm.get("http_urls"):
        out.append(Finding("IDX-18", WARNING, f"Sitemap lists {sm['http_urls']} http:// address{'es' if sm['http_urls'] > 1 else ''}",
                           "Your site is on https, so these addresses redirect; Google wants final addresses in sitemaps.",
                           "List https:// addresses only."))
    if sm.get("too_big"):
        out.append(Finding("IDX-18", WARNING, "Sitemap file is over Google's limit",
                           "Over 50,000 URLs or 50 MB: " + ", ".join(sm["too_big"][:2]), "Split it into several sitemaps under a sitemap index."))
    dns = facts.get("email_dns")
    if dns and not (dns["spf"] and dns["dmarc"]):
        missing = [x for x, ok in (("SPF", dns["spf"]), ("DMARC", dns["dmarc"])) if not ok]
        out.append(Finding("SEC-06", TIP, f"E-mail domain protection missing ({' and '.join(missing)})",
                           "Without SPF and DMARC anyone can send e-mail that looks like it's from your domain, and your own "
                           "order and contact e-mails are more likely to land in spam.",
                           "Add SPF and DMARC TXT records at your DNS host (Cloudflare: DNS > Email security)."))
    age = facts.get("domain_age")
    if age and age["months"] < 12:
        out.append(Finding("OFF-01", TIP, f"Young domain ({age['months']} months old)",
                           f"Registered {age['registered']}. Google says age itself isn't a ranking factor, but new sites have "
                           "few links, mentions and search history yet, so rankings usually take 6–12 months to build.",
                           "Focus on what age stands in for: earn links and mentions, and publish consistently."))
    return out
