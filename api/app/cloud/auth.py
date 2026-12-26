"""Access keys and Signature Version 4 checks.

A key is limited to queues and schedule groups whose names start with its prefixes.
"""

import base64
import hashlib
import hmac
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.errors import CloudError
from app.models import CloudKey
from app.platforms.aws import sign

# Amazon refuses a request signed more than this long ago or ahead.
SKEW = timedelta(minutes=15)
AUTHORIZATION = re.compile(
    r"AWS4-HMAC-SHA256 Credential=([^/,\s]+)/(\d{8})/([a-z0-9-]+)/([a-z0-9-]+)/aws4_request,"
    r" *SignedHeaders=([a-z0-9;-]+), *Signature=([0-9a-f]{64})"
)


@dataclass(frozen=True)
class Caller:
    key_id: str
    queue_prefix: str | None
    group_prefix: str | None

    def may_use_queue(self, name: str) -> bool:
        return self.queue_prefix is not None and name.startswith(self.queue_prefix)

    def may_use_group(self, name: str) -> bool:
        return self.group_prefix is not None and name.startswith(self.group_prefix)


def box(secret: str) -> Fernet:
    """Encrypts access key secrets with CLOUD_SECRET, which is not in the database."""
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


async def add_key(
    session: AsyncSession,
    server_secret: str,
    queue_prefix: str | None,
    group_prefix: str | None,
    key_id: str | None = None,
    key_secret: str | None = None,
) -> tuple[str, str]:
    key_id = key_id or "AKIA" + secrets.token_hex(8).upper()
    key_secret = key_secret or secrets.token_urlsafe(30)
    session.add(
        CloudKey(
            id=key_id,
            secret=box(server_secret).encrypt(key_secret.encode()),
            queue_prefix=queue_prefix,
            group_prefix=group_prefix,
        )
    )
    return key_id, key_secret


async def authenticate(
    session: AsyncSession,
    *,
    method: str,
    path: str,
    query: str,
    headers: Mapping[str, str],
    body: bytes,
    service: str,
    region: str,
    server_secret: str,
    now: datetime,
) -> Caller:
    """`path` and `query` are as sent, still percent-encoded. Header names are in lower case."""
    unknown = "InvalidClientTokenId" if service == "sqs" else "UnrecognizedClientException"
    mismatch = "SignatureDoesNotMatch" if service == "sqs" else "InvalidSignatureException"
    header = headers.get("authorization")
    if not header:
        raise CloudError("MissingAuthenticationToken", "The request is not signed.")
    found = AUTHORIZATION.fullmatch(header)
    if found is None:
        raise CloudError(mismatch, "Only a Signature Version 4 Authorization header is accepted.")
    key_id, date, key_region, key_service, names, signature = found.groups()
    signed = names.split(";")
    if "host" not in signed or "x-amz-date" not in signed:
        raise CloudError(mismatch, "The host and x-amz-date headers must be signed.")
    # Such as x-amz-target, which names the operation: unsigned, anyone could change it.
    if any(name.startswith("x-amz-") and name not in signed for name in headers):
        raise CloudError(mismatch, "Every x-amz- header must be signed.")
    try:
        when = datetime.strptime(headers.get("x-amz-date", ""), "%Y%m%dT%H%M%SZ")
        when = when.replace(tzinfo=UTC)
    except ValueError:
        raise CloudError(mismatch, "x-amz-date is missing or not a date.") from None
    if abs(now - when) > SKEW:
        raise CloudError(mismatch, "Signature expired: the request's date is too far from now.")
    if date != f"{when:%Y%m%d}" or key_region != region or key_service != service:
        raise CloudError(mismatch, f"The signature's scope must be for {service} in {region}.")
    key = await session.get(CloudKey, key_id)
    if key is None:
        raise CloudError(unknown, "The security token included in the request is invalid.")
    try:
        key_secret = box(server_secret).decrypt(key.secret).decode()
    except InvalidToken:
        raise CloudError(unknown, "This key was made with another CLOUD_SECRET.") from None
    try:
        url = httpx.URL(f"http://{headers['host']}{path}" + (f"?{query}" if query else ""))
        expected = sign(
            method,
            url,
            {name: headers[name] for name in signed},
            body,
            access_key=key_id,
            secret_key=key_secret,
            region=region,
            service=service,
            when=when,
        )["Authorization"]
    except (KeyError, httpx.InvalidURL, UnicodeError):
        raise CloudError(mismatch, "A signed header is missing or the address is bad.") from None
    if not hmac.compare_digest(expected.rpartition("=")[2], signature):
        raise CloudError(
            mismatch,
            "The request signature we calculated does not match the signature you provided.",
        )
    return Caller(key.id, key.queue_prefix, key.group_prefix)
