"""AWS Signature Version 4, for every AWS service a platform calls."""

import hashlib
import hmac
from collections.abc import Mapping
from datetime import datetime

import httpx


def sign(
    method: str,
    url: httpx.URL,
    headers: Mapping[str, str],
    body: bytes,
    *,
    access_key: str,
    secret_key: str,
    region: str,
    service: str,
    when: datetime,
) -> dict[str, str]:
    """Return the headers that sign the request. Add them to the request's own headers."""
    amz_date = when.strftime("%Y%m%dT%H%M%SZ")
    scope = f"{when:%Y%m%d}/{region}/{service}/aws4_request"
    signed = {name.lower(): value.strip() for name, value in headers.items()}
    signed["host"] = url.netloc.decode()
    signed["x-amz-date"] = amz_date
    names = sorted(signed)
    canonical_request = "\n".join(
        [
            method,
            url.copy_with(query=None).raw_path.decode(),
            "&".join(sorted(url.query.decode().split("&"))),
            "".join(f"{name}:{signed[name]}\n" for name in names),
            ";".join(names),
            hashlib.sha256(body).hexdigest(),
        ]
    )
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode()).hexdigest(),
        ]
    )
    key = _hmac(f"AWS4{secret_key}".encode(), f"{when:%Y%m%d}")
    key = _hmac(key, region)
    key = _hmac(key, service)
    key = _hmac(key, "aws4_request")
    signature = hmac.new(key, string_to_sign.encode(), hashlib.sha256).hexdigest()
    return {
        "x-amz-date": amz_date,
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
            f"SignedHeaders={';'.join(names)}, Signature={signature}"
        ),
    }


def _hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode(), hashlib.sha256).digest()
