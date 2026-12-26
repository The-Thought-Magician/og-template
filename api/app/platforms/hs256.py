"""A JSON Web Token signed with a shared secret (HS256, RFC 7519)."""

import base64
import hashlib
import hmac
import json
from collections.abc import Mapping


def _part(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def token(claims: Mapping[str, object], secret: str, **header: str) -> str:
    head = {"alg": "HS256", "typ": "JWT", **header}
    signed = ".".join(
        _part(json.dumps(part, separators=(",", ":")).encode()) for part in (head, dict(claims))
    )
    signature = hmac.new(secret.encode(), signed.encode(), hashlib.sha256).digest()
    return f"{signed}.{_part(signature)}"
