"""Logging and error monitoring.

- Logs go to stdout (Render collects them). LOG_FORMAT=json gives one JSON object
  per line, which log tools can search; the default is plain text for your laptop.
- Every web request gets a request id, added to each log line and returned in the
  X-Request-ID header, so a user's error report can be matched to the logs.
- SENTRY_DSN turns on Sentry (https://sentry.io, free tier is enough) for errors in
  web requests and background jobs. Without it, errors are only logged.
"""

from __future__ import annotations

import contextvars
import json
import logging
import sys
from datetime import datetime, timezone

from app import config

request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")

LOG_LEVEL = config.env("LOG_LEVEL", "INFO").upper()
LOG_FORMAT = config.env("LOG_FORMAT", "text")
SENTRY_DSN = config.env("SENTRY_DSN")
ENVIRONMENT = config.env("ENVIRONMENT", "production" if config.APP_URL.startswith("https") else "development")

_sentry_on = False


class _RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id.get()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": getattr(record, "request_id", "-"),
        }
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def setup_logging() -> None:
    root = logging.getLogger()
    if getattr(root, "_cw_configured", False):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(_RequestIdFilter())
    if LOG_FORMAT == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s"))
    root.handlers = [handler]
    root.setLevel(LOG_LEVEL)
    # Our own access log replaces uvicorn's, which lacks request ids and timings.
    logging.getLogger("uvicorn.access").disabled = True
    logging.getLogger("httpx").setLevel(logging.WARNING)
    root._cw_configured = True  # type: ignore[attr-defined]


def setup_sentry() -> bool:
    global _sentry_on
    if not SENTRY_DSN or _sentry_on:
        return _sentry_on
    try:
        import sentry_sdk
    except ImportError:
        logging.getLogger(__name__).warning("SENTRY_DSN is set but sentry-sdk isn't installed")
        return False
    sentry_sdk.init(
        dsn=SENTRY_DSN,
        environment=ENVIRONMENT,
        release=config.env("RENDER_GIT_COMMIT") or None,
        traces_sample_rate=float(config.env("SENTRY_TRACES_SAMPLE_RATE", "0")),
        send_default_pii=False,
    )
    _sentry_on = True
    return True


def capture_exception(exc: BaseException) -> None:
    if _sentry_on:
        import sentry_sdk

        sentry_sdk.capture_exception(exc)


def setup() -> None:
    setup_logging()
    setup_sentry()
