"""AWS Signature Version 4, for every AWS service a platform calls.

https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_sigv-create-signed-request.html
https://docs.aws.amazon.com/AmazonS3/latest/developerguide/sigv4-query-string-auth.html
"""

import hashlib
import hmac
import re
from collections.abc import Mapping
from datetime import datetime
from urllib.parse import parse_qsl, quote, unquote_to_bytes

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
    session_token: str | None = None,
) -> dict[str, str]:
    """Return the headers that sign the request. Add them to the request's own headers."""
    body_hash = hashlib.sha256(body).hexdigest()
    added = {"x-amz-date": when.strftime("%Y%m%dT%H%M%SZ")}
    if session_token:
        added["x-amz-security-token"] = session_token
    if service == "s3":
        added["x-amz-content-sha256"] = body_hash
    signed = {name.lower(): " ".join(value.split()) for name, value in headers.items()}
    signed |= added
    # A server that checks a signature passes the Host exactly as it was sent.
    signed.setdefault("host", url.netloc.decode())
    names = sorted(signed)
    canonical_request = "\n".join(
        [
            method,
            _path(url, service),
            _query(parse_qsl(url.query.decode(), keep_blank_values=True, encoding="latin-1")),
            "".join(f"{name}:{signed[name]}\n" for name in names),
            ";".join(names),
            body_hash,
        ]
    )
    signature, scope = _signature(canonical_request, secret_key, region, service, when)
    return added | {
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
            f"SignedHeaders={';'.join(names)}, Signature={signature}"
        ),
    }


def presign_s3(
    method: str,
    url: httpx.URL,
    *,
    access_key: str,
    secret_key: str,
    region: str,
    when: datetime,
    expires: int,
    session_token: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> str:
    """Return an S3 address that works for `expires` seconds. Treat it as a secret.

    GET downloads and PUT uploads. In the object's address, encode the key with `quote`.
    A request must send every one of `headers` with the same value.
    """
    if not 1 <= expires <= 604800:
        raise ValueError("An S3 address can last from 1 second to 7 days.")
    signed = {name.lower(): value for name, value in (headers or {}).items()}
    signed["host"] = url.netloc.decode()
    names = ";".join(sorted(signed))
    params = parse_qsl(url.query.decode(), keep_blank_values=True, encoding="latin-1")
    params += [
        ("X-Amz-Algorithm", "AWS4-HMAC-SHA256"),
        ("X-Amz-Credential", f"{access_key}/{when:%Y%m%d}/{region}/s3/aws4_request"),
        ("X-Amz-Date", when.strftime("%Y%m%dT%H%M%SZ")),
        ("X-Amz-Expires", str(expires)),
        ("X-Amz-SignedHeaders", names),
    ]
    if session_token:
        params.append(("X-Amz-Security-Token", session_token))
    path = _path(url, "s3")
    query = _query(params)
    host = url.netloc.decode()
    lines = "".join(f"{name}:{signed[name]}\n" for name in sorted(signed))
    canonical_request = "\n".join([method, path, query, lines, names, "UNSIGNED-PAYLOAD"])
    signature, _ = _signature(canonical_request, secret_key, region, "s3", when)
    return f"{url.scheme}://{host}{path}?{query}&X-Amz-Signature={signature}"


def _path(url: httpx.URL, service: str) -> str:
    path = url.raw_path.decode().partition("?")[0]
    # S3 encodes the object's name once. Every other service encodes the sent path a second time.
    if service == "s3":
        return quote(unquote_to_bytes(path))
    return quote(re.sub("//+", "/", path))


def _query(params: list[tuple[str, str]]) -> str:
    # latin-1 gives back the exact bytes parse_qsl read, even ones that are not UTF-8.
    encoded = sorted(
        (quote(name.encode("latin-1"), safe=""), quote(value.encode("latin-1"), safe=""))
        for name, value in params
    )
    return "&".join(f"{name}={value}" for name, value in encoded)


def _signature(
    canonical_request: str, secret_key: str, region: str, service: str, when: datetime
) -> tuple[str, str]:
    scope = f"{when:%Y%m%d}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            when.strftime("%Y%m%dT%H%M%SZ"),
            scope,
            hashlib.sha256(canonical_request.encode()).hexdigest(),
        ]
    )
    key = f"AWS4{secret_key}".encode()
    for part in scope.split("/"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return hmac.new(key, string_to_sign.encode(), hashlib.sha256).hexdigest(), scope
