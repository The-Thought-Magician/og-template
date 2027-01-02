"""Azure Queue Storage sign-in: Shared Key, or a Shared Access Signature in the query.

Both are checked with the account key, which the server keeps encrypted with CLOUD_SECRET. The
account is the first segment of the path, the path-style address the official client needs on
a local address. The canonical resource repeats the account, as the client signs it.
"""

import base64
import hashlib
import hmac
import re
import secrets
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Final
from urllib.parse import parse_qsl

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth, tokens
from app.cloud.auth import Caller, azure_tenant, box, server_secret
from app.cloud.call import Call, Refused
from app.config import Settings
from app.models import CloudKey

KIND: Final = "azure-storage"
# Azure refuses a request whose date is more than this far from its clock.
SKEW: Final = timedelta(minutes=15)
SHARED_KEY = re.compile(r"SharedKey ([a-z0-9]{3,24}):(\S+)")
# The headers Azure's string to sign lists in order, the SDK's byte_range being Range.
STANDARD = (
    "content-encoding",
    "content-language",
    "content-length",
    "content-md5",
    "content-type",
    "date",
    "if-modified-since",
    "if-match",
    "if-none-match",
    "if-unmodified-since",
    "range",
)
# The permission letter of a queue operation, by the verb.
PERMISSION: Final = {"GET": "r", "POST": "a", "PUT": "u", "DELETE": "p"}
DENIED: Final = "AuthenticationFailed"
# A bearer token from our Entra address is for this audience; Key Vault's tokens are for another.
BEARER_AUDIENCE: Final = "https://storage.azure.com"
STORAGE_SCOPE: Final = "https://storage.azure.com/.default"
# The longest life of a user delegation key: 7 days, as Azure's docs say (not read from a page).
DELEGATION_MAX: Final = timedelta(days=7)
# The fields of a user delegation key, as a signature names them, in the order they are hashed.
DELEGATION_FIELDS: Final = ("skoid", "sktid", "skt", "ske", "sks", "skv")


async def make_key(
    session: AsyncSession, settings: Settings, account: str, queue_prefix: str | None
) -> str:
    """Makes the account key of a storage account and returns it, base64, to be copied once."""
    raw = secrets.token_bytes(64)
    session.add(
        CloudKey(
            id=account,
            cloud=KIND,
            secret=box(server_secret(settings)).encrypt(raw),
            queue_prefix=queue_prefix,
        )
    )
    return base64.b64encode(raw).decode()


def _refuse(message: str, status: int = 403) -> Refused:
    return Refused(DENIED, message, status)


def _account_key(key: CloudKey, settings: Settings) -> bytes:
    if key.secret is None:
        raise _refuse("The account key is missing.")
    return box(server_secret(settings)).decrypt(key.secret)


def _segments(raw_path: str) -> list[str]:
    return [part for part in raw_path.split("/") if part]


def string_to_sign(
    method: str, raw_path: str, query: str, headers: dict[str, str], account: str
) -> str:
    """Azure's string to sign for Shared Key. `raw_path` and `query` are as sent."""
    lines = [method]
    for name in STANDARD:
        value = headers.get(name, "")
        if name == "content-length" and value == "0":
            value = ""
        # With x-ms-date sent, Azure signs the Date line as empty.
        if name == "date" and "x-ms-date" in headers:
            value = ""
        lines.append(value)
    text = "\n".join(lines) + "\n"
    for name in sorted(name for name in headers if name.startswith("x-ms-")):
        text += f"{name}:{headers[name].strip()}\n"
    text += f"/{account}{raw_path}"
    grouped: dict[str, list[str]] = {}
    for name, value in parse_qsl(query, keep_blank_values=True):
        grouped.setdefault(name.lower(), []).append(value)
    for name in sorted(grouped):
        text += f"\n{name}:{','.join(grouped[name])}"
    return text


def _check_date(headers: Mapping[str, str], now: datetime) -> None:
    text = headers.get("x-ms-date") or headers.get("date")
    if not text:
        raise _refuse("The request has no x-ms-date header.")
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        raise _refuse("The request date is not a date.") from None
    if abs(now - when.astimezone(UTC)) > SKEW:
        raise _refuse("Server failed to authenticate the request: the date is too far away.")


def _verify(key: bytes, text: str, given: str) -> None:
    mac = hmac.new(key, text.encode(), hashlib.sha256).digest()
    # Bytes on both sides: compare_digest refuses a text with a non-ASCII character.
    if not hmac.compare_digest(base64.b64encode(mac), given.encode()):
        raise _refuse("Server failed to authenticate the request. Make sure the value is right.")


async def _shared_key(call: Call, header: str) -> Caller:
    found = SHARED_KEY.fullmatch(header)
    if found is None:
        raise _refuse("The Authorization header is not a Shared Key.")
    account, given = found.groups()
    request = call.request
    if _segments(request.raw_path)[:1] != [account]:
        raise _refuse("The account in the path is not the one signed.")
    key = await call.session.get(CloudKey, account)
    if key is None or key.cloud != KIND:
        raise _refuse("The account is not known.")
    _check_date(request.headers, call.now)
    text = string_to_sign(
        request.method, request.raw_path, request.query, dict(request.headers), account
    )
    _verify(_account_key(key, call.settings), text, given)
    return Caller(key.id, key.queue_prefix, None, KIND, None)


def _expiry(text: str) -> datetime:
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        raise _refuse("The signature expiry is not a date.") from None


async def _sas(call: Call, query: dict[str, str]) -> Caller:
    request = call.request
    segments = _segments(request.raw_path)
    if len(segments) < 2:
        raise _refuse("A signature names one queue, in the path.")
    account, queue = segments[0], segments[1]
    key = await call.session.get(CloudKey, account)
    if key is None or key.cloud != KIND:
        raise _refuse("The account is not known.")
    if "si" in query or "sr" in query:
        raise _refuse("A stored access policy or another resource is not accepted.")
    if "sip" in query:
        raise _refuse("An IP restriction on a signature is not enforced here, so it is refused.")
    if "skoid" in query:
        return await _delegated(call, query, account, queue)
    expires = _expiry(query.get("se", ""))
    if expires <= call.now:
        raise _refuse("Server failed to authenticate the request: the signature has expired.")
    if "st" in query and _expiry(query["st"]) > call.now:
        raise _refuse("Server failed to authenticate the request: the signature is not yet valid.")
    letter = PERMISSION.get(request.method)
    if letter is None or letter not in query.get("sp", ""):
        raise _refuse("The signature does not allow this operation.")
    text = "\n".join(
        [
            query.get("sp", ""),
            query.get("st", ""),
            query.get("se", ""),
            f"/queue/{account}/{queue}",
            query.get("si", ""),
            query.get("sip", ""),
            query.get("spr", ""),
            query.get("sv", ""),
        ]
    )
    _verify(_account_key(key, call.settings), text, query.get("sig", ""))
    return Caller(key.id, key.queue_prefix, None, KIND, None)


def issue_bearer(settings: Settings, key_id: str, now: datetime) -> str:
    """A bearer token for the storage audience, for a client key. The token address that gives
    it out is the one Key Vault uses, so that address must pick this audience from the scope."""
    claims = {"key": key_id, "aud": BEARER_AUDIENCE, "tid": azure_tenant(settings)}
    return tokens.issue(server_secret(settings), "azure", claims, now)


async def bearer_caller(call: Call, token: str) -> Caller:
    """The caller of a bearer token for the storage audience. Its key must still exist."""
    try:
        claims = tokens.check(server_secret(call.settings), token, "azure", call.now)
    except tokens.TokenError as error:
        raise _refuse(str(error), 401) from None
    if claims.get("aud") != BEARER_AUDIENCE:
        raise _refuse("The token is for another resource.", 401)
    key_id = claims.get("key")
    key = await call.session.get(CloudKey, key_id) if isinstance(key_id, str) else None
    if key is None or key.cloud != "azure":
        raise _refuse("The key this token was given to is gone.", 401)
    return Caller(key.id, key.queue_prefix, None, "azure", None)


def delegation_value(settings: Settings, account: str, fields: dict[str, str]) -> bytes:
    """The raw value of a user delegation key, an HMAC of its own fields with our secret. Nothing
    is stored: a signature is checked by making the same value again."""
    text = "\n".join([account, *(fields[name] for name in DELEGATION_FIELDS)])
    secret = server_secret(settings).encode()
    return hmac.new(secret, b"user-delegation\n" + text.encode(), hashlib.sha256).digest()


async def _delegated(call: Call, query: dict[str, str], account: str, queue: str) -> Caller:
    """A user delegation SAS: its key is one of ours, from a bearer caller, and the signature is
    made with the key's value. The string to sign is the queue layout the official SDK signs: the
    delegated user fields are skdutid and sduoid, both empty for us."""
    for name in (*DELEGATION_FIELDS, "se", "sp", "sv", "sig"):
        if name not in query:
            raise _refuse(f"The signature lacks {name}.")
    if query["sks"] != "q":
        raise _refuse("The delegation key is not for the queue service.")
    if query["sktid"] != azure_tenant(call.settings):
        raise _refuse("The delegation key is not from this server's tenant.")
    key = await call.session.get(CloudKey, query["skoid"])
    if key is None or key.cloud != "azure":
        raise _refuse("The key that signed this is gone.")
    starts, ends = _expiry(query["skt"]), _expiry(query["ske"])
    if starts > call.now + SKEW or ends <= call.now:
        raise _refuse("Server failed to authenticate the request: the key is not valid now.")
    if _expiry(query["se"]) <= call.now:
        raise _refuse("Server failed to authenticate the request: the signature has expired.")
    letter = PERMISSION.get(call.request.method)
    if letter is None or letter not in query.get("sp", ""):
        raise _refuse("The signature does not allow this operation.")
    text = "\n".join(
        [
            query["sp"],
            query.get("st", ""),
            query["se"],
            f"/queue/{account}/{queue}",
            query["skoid"],
            query["sktid"],
            query["skt"],
            query["ske"],
            query["sks"],
            query["skv"],
            query.get("skdutid", ""),
            query.get("sduoid", ""),
            query.get("sip", ""),
            query.get("spr", ""),
            query["sv"],
        ]
    )
    fields = {name: query[name] for name in DELEGATION_FIELDS}
    value = delegation_value(call.settings, account, fields)
    _verify(value, text, query["sig"])
    return Caller(key.id, key.queue_prefix, None, KIND, None)


async def caller(call: Call) -> Caller:
    """The storage caller: a bearer token, a Shared Key, or a signature in the query."""
    token = auth.bearer(call.request.headers)
    if token is not None:
        return await bearer_caller(call, token)
    header = call.request.headers.get("authorization")
    if header is not None:
        return await _shared_key(call, header)
    query = dict(parse_qsl(call.request.query, keep_blank_values=True))
    if "sig" in query:
        return await _sas(call, query)
    raise _refuse("No authentication was sent: use a Shared Key, or a signature in the query.")
