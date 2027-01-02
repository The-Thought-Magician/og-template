"""What the Azure mail and AI calls share: the keys, the HMAC signature of Communication Services,
and the date window.

A key is found by what it holds, not by its name: a signature or an api-key is checked against each
stored secret of its kind. The server keeps each secret encrypted with CLOUD_SECRET, so this needs
that secret to read them. It is fine for a few keys; a very long list would need an index.
"""

import base64
import hashlib
import hmac
import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from uuid import UUID

from cryptography.fernet import InvalidToken
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import box, server_secret
from app.cloud.call import Call, Refused
from app.config import Settings
from app.models import CloudKey

KIND_MAIL = "azure-mail"
KIND_AI = "azure-ai"
# Azure Communication Services refuses a date far from its clock. The window is not in its docs
# (not confirmed), so this server uses the 15 minutes that Azure Storage uses.
SKEW = timedelta(minutes=15)
UNAUTHORIZED = "Unauthorized"
HMAC_HEADER = re.compile(
    r"HMAC-SHA256 SignedHeaders=x-ms-date;host;x-ms-content-sha256&Signature=([A-Za-z0-9+/]+=*)"
)


def _refuse(message: str) -> Refused:
    return Refused(UNAUTHORIZED, message, 401)


async def make_key(
    session: AsyncSession,
    settings: Settings,
    kind: str,
    key_id: str,
    *,
    mail_prefix: str | None = None,
    ai_prefix: str | None = None,
    ai_user_id: UUID | None = None,
) -> str:
    """Makes one key and returns its text, base64, to be copied once. Only the encrypted secret
    is kept. For mail this text is the access key of the connection string; for AI it is the
    api-key header."""
    raw = secrets.token_bytes(64)
    session.add(
        CloudKey(
            id=key_id,
            cloud=kind,
            secret=box(server_secret(settings)).encrypt(raw),
            mail_prefix=mail_prefix,
            ai_prefix=ai_prefix,
            ai_user_id=ai_user_id,
        )
    )
    return base64.b64encode(raw).decode()


async def key_matching(
    session: AsyncSession,
    settings: Settings,
    kind: str,
    accept: Callable[[bytes], bool],
) -> CloudKey | None:
    """The first key of the kind whose secret `accept` takes, or None."""
    keys = await session.scalars(
        select(CloudKey).where(CloudKey.cloud == kind).order_by(CloudKey.id)
    )
    fernet = box(server_secret(settings))
    for key in keys:
        if key.secret is None:
            continue
        try:
            raw = fernet.decrypt(key.secret)
        except InvalidToken:
            # Only the fact is said: the secret itself is never shown.
            raise Refused(UNAUTHORIZED, "A key was made with another CLOUD_SECRET.", 401) from None
        if accept(raw):
            return key
    return None


def content_hash(body: bytes) -> str:
    """The x-ms-content-sha256 value: base64 of the SHA-256 of the body, empty body included."""
    return base64.b64encode(hashlib.sha256(body).digest()).decode()


def signature(
    raw_key: bytes, verb: str, path_and_query: str, date: str, host: str, digest: str
) -> str:
    """The HMAC-SHA256 of Azure's string to sign, keyed with the decoded access key."""
    text = f"{verb}\n{path_and_query}\n{date};{host};{digest}"
    return base64.b64encode(hmac.new(raw_key, text.encode(), hashlib.sha256).digest()).decode()


def check_date(text: str, now: datetime) -> None:
    """Refuses a missing date, a date that is not one, and one too far from the server's clock."""
    if not text:
        raise _refuse("The request has no x-ms-date header.")
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        raise _refuse("The x-ms-date header is not a date.") from None
    if when.tzinfo is None or abs(now - when.astimezone(UTC)) > SKEW:
        raise _refuse("The request date is too far from the server's clock.")


async def hmac_key(call: Call, header: str) -> CloudKey:
    """The mail key whose access key signed this request. Raises Refused when none did."""
    found = HMAC_HEADER.fullmatch(header)
    if found is None:
        raise _refuse("The Authorization header is not an HMAC signature of this service.")
    given = found.group(1).encode()
    request = call.request
    digest = request.headers.get("x-ms-content-sha256", "")
    if not hmac.compare_digest(digest.encode(), content_hash(request.body).encode()):
        raise _refuse("The body does not match x-ms-content-sha256.")
    check_date(request.headers.get("x-ms-date", ""), call.now)
    host = request.headers.get("host", "")
    if not host:
        raise _refuse("The request has no host header, which the signature covers.")
    path_and_query = request.raw_path + (f"?{request.query}" if request.query else "")
    date = request.headers.get("x-ms-date", "")

    def accept(raw: bytes) -> bool:
        mac = signature(raw, request.method.upper(), path_and_query, date, host, digest)
        return hmac.compare_digest(mac.encode(), given)

    key = await key_matching(call.session, call.settings, KIND_MAIL, accept)
    if key is None:
        raise _refuse("Server failed to authenticate the request. Check the signature.")
    return key


async def api_key_key(call: Call, given: str) -> CloudKey:
    """The AI key whose api-key header this is. Raises Refused when none is."""
    key = await key_matching(
        call.session,
        call.settings,
        KIND_AI,
        lambda raw: hmac.compare_digest(base64.b64encode(raw), given.encode()),
    )
    if key is None:
        raise _refuse("Access denied due to invalid subscription key. Make sure the key is right.")
    return key
