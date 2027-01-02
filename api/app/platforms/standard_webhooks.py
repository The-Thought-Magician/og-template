"""Standard Webhooks signatures, as Polar and Dodo Payments send them (standardwebhooks.com).

The signed text is `id.timestamp.body`, signed with HMAC-SHA256. The key is the base64 part of the
secret after `whsec_`. The header holds `v1,<base64>` values, and one of them must match.
"""

import base64
import hashlib
import hmac
import time
from collections.abc import Mapping

SECRET_PREFIX = "whsec_"


class Refused(Exception):
    """The webhook has no signature headers, is too old, or was not signed with this secret."""


def verify(secret: str, body: bytes, headers: Mapping[str, str], tolerance_seconds: int) -> None:
    message_id = headers.get("webhook-id", "")
    stamp = headers.get("webhook-timestamp", "")
    given = headers.get("webhook-signature", "")
    if not (message_id and stamp.isascii() and stamp.isdigit() and given):
        raise Refused
    if abs(time.time() - int(stamp)) > tolerance_seconds:
        raise Refused
    try:
        key = base64.b64decode(secret.removeprefix(SECRET_PREFIX), validate=True)
    except ValueError:
        raise Refused from None
    signed = f"{message_id}.{stamp}.".encode() + body
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    pairs = [part.partition(",") for part in given.split()]
    # Bytes, so a value with characters outside ASCII is refused and not an error.
    matches = [
        hmac.compare_digest(expected.encode(), value.encode())
        for version, _, value in pairs
        if version == "v1"
    ]
    if not any(matches):
        raise Refused
