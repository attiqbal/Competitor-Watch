"""All settings come from environment variables (or a .env file).

Every external service is optional. Without a key the app still runs:
- no RESEND_API_KEY      -> emails are not sent; digests are kept and shown in the web app,
                            and login links are printed to the log.
- no ANTHROPIC_API_KEY   -> digests use plain template wording instead of AI explanations.
- no DATAFORSEO_LOGIN    -> keyword ranking changes are skipped.
"""

import os
from pathlib import Path


def _load_dotenv() -> None:
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


APP_NAME = env("APP_NAME", "Competitor Watch")
APP_URL = env("APP_URL", "http://localhost:8000").rstrip("/")
SECRET_KEY = env("SECRET_KEY", "dev-only-change-me")
DATABASE_PATH = env("DATABASE_PATH", "data/app.db")
TIMEZONE = env("TIMEZONE", "Europe/London")

# Email (https://resend.com)
RESEND_API_KEY = env("RESEND_API_KEY")
EMAIL_FROM = env("EMAIL_FROM", "Competitor Watch <onboarding@resend.dev>")

# AI explanations (https://console.anthropic.com)
ANTHROPIC_API_KEY = env("ANTHROPIC_API_KEY")
AI_MODEL = env("AI_MODEL", "claude-opus-5-5")

# Keyword rankings (https://dataforseo.com)
DATAFORSEO_LOGIN = env("DATAFORSEO_LOGIN")
DATAFORSEO_PASSWORD = env("DATAFORSEO_PASSWORD")
DATAFORSEO_LOCATION_CODE = int(env("DATAFORSEO_LOCATION_CODE", "2826"))  # 2826 = United Kingdom

# One-click fixes for Shopify stores (app/fixes/). Create the app in Shopify's Dev Dashboard
# (see docs/auto-fix.md); without these, Shopify connect is switched off and the fixes page
# still offers ready-to-paste fixes.
SHOPIFY_API_KEY = env("SHOPIFY_API_KEY")            # the app's client id
SHOPIFY_API_SECRET = env("SHOPIFY_API_SECRET")      # the app's client secret
SHOPIFY_SCOPES = env("SHOPIFY_SCOPES", "read_products,write_products,write_files,read_orders,read_reports")
SHOPIFY_API_VERSION = env("SHOPIFY_API_VERSION", "2026-10")
SHOPIFY_EMBED_HANDLE = env("SHOPIFY_EMBED_HANDLE", "seo-schema")  # blocks/<handle>.liquid in the theme app extension
# Key that encrypts stored Shopify tokens. Defaults to one derived from SECRET_KEY.
TOKEN_ENCRYPTION_KEY = env("TOKEN_ENCRYPTION_KEY")
# Where "done for you" fix requests are emailed (defaults to the admin emails).
FIX_REQUESTS_EMAIL = env("FIX_REQUESTS_EMAIL")

# Crawling
MAX_PRODUCTS_PER_COMPETITOR = int(env("MAX_PRODUCTS_PER_COMPETITOR", "30"))
MAX_COMPETITORS_PER_USER = int(env("MAX_COMPETITORS_PER_USER", "5"))
CRAWL_DELAY_SECONDS = float(env("CRAWL_DELAY_SECONDS", "1.0"))
USER_AGENT = env(
    "USER_AGENT",
    f"CompetitorWatchBot/0.1 (+{APP_URL}/bot)",
)

# Schedules (cron style, in TIMEZONE)
CHECK_HOUR = int(env("CHECK_HOUR", "3"))          # daily check of competitor pages
DIGEST_DAY = env("DIGEST_DAY", "mon")              # weekly digest day
DIGEST_HOUR = int(env("DIGEST_HOUR", "8"))
WEEKLY_CHECK_HOUR = int(env("WEEKLY_CHECK_HOUR", "20"))  # the evening before the digest
MAINTENANCE_HOUR = int(env("MAINTENANCE_HOUR", "2"))     # nightly backup and clean-up
ENABLE_SCHEDULER = env("ENABLE_SCHEDULER", "1") == "1"
ENABLE_WORKERS = env("ENABLE_WORKERS", "1") == "1"   # background job threads

# Production = served over https. Turns on secure cookies, HSTS, and the checks below.
IS_PRODUCTION = APP_URL.startswith("https") or env("ENVIRONMENT") == "production"

# Who runs the service. Shown on the privacy, terms and contact pages. UK law (the E-Commerce
# Regulations 2002) requires a trading name, a postal address and an email address on the site.
COMPANY_NAME = env("COMPANY_NAME")              # e.g. "Example Ltd" or your own name if a sole trader
COMPANY_ADDRESS = env("COMPANY_ADDRESS")        # postal address, one line
COMPANY_NUMBER = env("COMPANY_NUMBER")          # Companies House number, if a limited company
VAT_NUMBER = env("VAT_NUMBER")                  # if VAT-registered
SUPPORT_EMAIL = env("SUPPORT_EMAIL")            # where customers write to you
# Anonymous reports (made without signing in) are deleted after this many days.
ANON_REPORT_DAYS = int(env("ANON_REPORT_DAYS", "90"))

# Admin: comma-separated emails allowed to see /admin
ADMIN_EMAILS = {e.strip().lower() for e in env("ADMIN_EMAILS").split(",") if e.strip()}


def check_production_settings() -> None:
    """Refuse to start a public server with settings that would make it unsafe."""
    if not IS_PRODUCTION:
        return
    problems = []
    if SECRET_KEY in ("", "dev-only-change-me", "change-me-to-a-long-random-string") or len(SECRET_KEY) < 32:
        problems.append("SECRET_KEY must be a random string of at least 32 characters")
    if not RESEND_API_KEY:
        problems.append("RESEND_API_KEY is needed in production, or nobody can sign in")
    if problems:
        raise RuntimeError("Unsafe production settings: " + "; ".join(problems))
