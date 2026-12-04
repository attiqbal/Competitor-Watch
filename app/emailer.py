"""Send email through Resend (https://resend.com). Without a key, emails are only logged."""

import logging

import httpx

from app import config

log = logging.getLogger(__name__)


def send(to: str, subject: str, html: str) -> bool:
    if not config.RESEND_API_KEY:
        log.warning("RESEND_API_KEY not set; not emailing %s: %s", to, subject)
        return False
    resp = httpx.post(
        "https://api.resend.com/emails",
        headers={"Authorization": f"Bearer {config.RESEND_API_KEY}"},
        json={"from": config.EMAIL_FROM, "to": [to], "subject": subject, "html": html},
        timeout=30,
    )
    if resp.status_code >= 300:
        log.error("Resend error %s: %s", resp.status_code, resp.text[:300])
        return False
    return True
