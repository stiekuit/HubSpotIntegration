"""Check that a webhook really came from HubSpot (signature version 3)."""

import base64
import hashlib
import hmac
import time

MAX_AGE_MS = 5 * 60 * 1000


def sign(secret: str, method: str, url: str, body: bytes, timestamp: str) -> str:
    message = method.encode() + url.encode() + body + timestamp.encode()
    return base64.b64encode(hmac.new(secret.encode(), message, hashlib.sha256).digest()).decode()


def is_valid(
    *, secret: str, method: str, url: str, body: bytes, timestamp: str, signature: str,
    now_ms: int | None = None,
) -> bool:
    if not (secret and signature and timestamp.isascii() and timestamp.isdigit()):
        return False
    now = int(time.time() * 1000) if now_ms is None else now_ms
    if abs(now - int(timestamp)) > MAX_AGE_MS:
        return False
    expected = sign(secret, method, url, body, timestamp)
    return hmac.compare_digest(expected.encode(), signature.encode())
