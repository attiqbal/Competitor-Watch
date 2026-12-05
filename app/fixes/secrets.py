"""Encrypt Shopify tokens before they go into the database (Fernet: AES-128-CBC + HMAC-SHA256).

The key is TOKEN_ENCRYPTION_KEY if set (a Fernet key), otherwise one derived from SECRET_KEY,
so changing SECRET_KEY makes stored tokens unreadable and stores must reconnect.
"""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app import config


def _fernet() -> Fernet:
    key = config.TOKEN_ENCRYPTION_KEY
    if not key:
        digest = hashlib.sha256(b"competitor-watch/shopify-token/" + config.SECRET_KEY.encode()).digest()
        key = base64.urlsafe_b64encode(digest).decode()
    return Fernet(key.encode())


def seal(value: str | None) -> str | None:
    if value is None:
        return None
    return _fernet().encrypt(value.encode()).decode()


def unseal(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken:
        return None
