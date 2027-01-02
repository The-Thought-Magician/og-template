"""Sign-in of Cosmos DB for NoSQL: the master key, a resource token, or an Entra token.

The SDK sends no account name, only the key, so the server tries each Cosmos key against the
signature. A key is on once it has a `databases` setting, whose text is the database name prefix
("" is every name). A resource token is one the server issued for a user's permission: it names a
resource link and a mode (Read or All), and it lasts the seconds the client asked for, at most a
day. An Entra token has to be one this server issued for the Cosmos audience; role assignments
of the real service are not modelled, so such a caller has full access to its key's accounts.
"""

import base64
import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Final
from urllib.parse import unquote

from app.cloud import tokens
from app.cloud.auth import box, server_secret
from app.cloud.call import Call
from app.cloud.data.azure_errors import Failure, cosmos
from app.config import Settings
from app.models import CloudKey

KIND: Final = "azure-cosmos"
AUDIENCE: Final = "https://cosmos.azure.com"
SKEW: Final = timedelta(minutes=15)
DEFAULT_SECONDS: Final = 18000
MAX_SECONDS: Final = 86400


@dataclass(frozen=True)
class Grant:
    """What a resource token allows: a link and everything under it, for Read or All."""

    resource: str
    mode: str


@dataclass(frozen=True)
class CosmosCaller:
    account: str
    # The database name prefix of the key; "" is every name.
    prefix: str
    # None for the master key and for Entra callers, which may do everything on their key.
    grant: Grant | None


def database_prefix(key: CloudKey) -> str | None:
    value = (key.settings or {}).get("databases")
    return value if isinstance(value, str) else None


def _refuse(message: str, status: int = 401) -> Failure:
    return cosmos("Unauthorized", message, status)


def split_authorization(header: str) -> dict[str, str]:
    """`type=...&ver=...&sig=...`, read by hand: a plus sign in the signature is not a space."""
    out: dict[str, str] = {}
    for item in unquote(header).split("&"):
        name, sep, value = item.partition("=")
        if sep:
            out[name.strip()] = value
    return out


def resource_of(raw_path: str) -> tuple[str, str]:
    """The resource type and the link the signature covers, from the path of the request.

    With an odd number of segments the last one is the type and the link is its owner, as in a
    create or a list; with an even number the type is before the id and the link is the path."""
    segments = [part for part in raw_path.split("/") if part]
    if not segments:
        return "", ""
    if len(segments) % 2 == 1:
        return segments[-1], "/".join(segments[:-1])
    return segments[-2], "/".join(segments)


def master_signature(key: bytes, verb: str, rtype: str, link: str, x_date: str, date: str) -> str:
    text = f"{verb.lower()}\n{rtype.lower()}\n{link}\n{x_date.lower()}\n{date.lower()}\n"
    return base64.b64encode(hmac.new(key, text.encode(), hashlib.sha256).digest()).decode()


def _date(headers: Mapping[str, str], now: datetime) -> tuple[str, str]:
    x_date = headers.get("x-ms-date", "")
    date = headers.get("date", "")
    text = x_date or date
    if not text:
        raise _refuse("The request has no date.")
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        raise _refuse("The request date is not a date.") from None
    if abs(now - when.astimezone(UTC)) > SKEW:
        raise _refuse("The request date is too far from the server's clock.")
    return x_date, date


def _secret_key(settings: Settings) -> bytes:
    return hashlib.sha256(b"cosmos-resource\n" + server_secret(settings).encode()).digest()


def issue_resource(
    settings: Settings, key_id: str, resource: str, mode: str, seconds: int, now: datetime
) -> str:
    """A resource token for a permission. Its lifetime is the seconds asked, within the limits."""
    life = min(max(seconds, 1), MAX_SECONDS)
    body = {"key": key_id, "res": resource, "mode": mode, "exp": int(now.timestamp()) + life}
    payload = base64.urlsafe_b64encode(json.dumps(body, sort_keys=True).encode()).decode()
    payload = payload.rstrip("=")
    mac = hmac.new(_secret_key(settings), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{mac}"


def _read_resource(settings: Settings, token: str, now: datetime) -> dict[str, object]:
    payload, _, mac = token.partition(".")
    expected = hmac.new(_secret_key(settings), payload.encode(), hashlib.sha256).hexdigest()
    if not mac or not hmac.compare_digest(expected, mac):
        raise _refuse("The resource token is not one this server issued.")
    padded = payload + "=" * (-len(payload) % 4)
    try:
        body = json.loads(base64.urlsafe_b64decode(padded))
    except ValueError:
        raise _refuse("The resource token is not readable.") from None
    if not isinstance(body, dict) or int(body.get("exp", 0)) <= int(now.timestamp()):
        raise _refuse("The resource token has expired.")
    return body


def _allowed(grant: Grant, verb: str, link: str) -> None:
    covered = link == grant.resource or link.startswith(grant.resource + "/")
    if not covered:
        raise _refuse("The resource token does not cover this resource.", 403)
    if grant.mode == "Read" and verb.upper() not in ("GET", "HEAD"):
        raise _refuse("The resource token allows only reads.", 403)


ACCOUNT = re.compile(r"[a-z0-9][a-z0-9-]{2,42}[a-z0-9]")


def account_of(host: str) -> str:
    """The account named by the address the client calls: its first label, as in <account>.host.
    An address with no dot, or an IP address, names no account."""
    name = host.split(":")[0].strip().lower()
    if "." not in name:
        return ""
    label = name.split(".")[0]
    return label if ACCOUNT.fullmatch(label) else ""


async def _master(call: Call, parts: dict[str, str], raw_path: str) -> CosmosCaller:
    x_date, date = _date(call.request.headers, call.now)
    rtype, link = resource_of(raw_path)
    # The account comes from the address first, so only its own key is ever opened.
    name = account_of(call.request.headers.get("host", ""))
    key = await call.session.get(CloudKey, f"cosmos-{name}") if name else None
    prefix = database_prefix(key) if key is not None and key.cloud == KIND else None
    if key is None or prefix is None or key.secret is None:
        raise _refuse("The account in the address is not known, or its master key is off.")
    raw = box(server_secret(call.settings)).decrypt(key.secret)
    given = parts.get("sig", "")
    for candidate in dict.fromkeys((link, link.lower())):
        text = master_signature(raw, call.request.method, rtype, candidate, x_date, date)
        if hmac.compare_digest(text.encode(), given.encode()):
            return CosmosCaller(key.id, prefix, None)
    raise _refuse("The input authorization token can't serve the request. Check the master key.")


async def _resource(call: Call, token: str, raw_path: str) -> CosmosCaller:
    body = _read_resource(call.settings, token, call.now)
    key_id = body.get("key")
    key = await call.session.get(CloudKey, key_id) if isinstance(key_id, str) else None
    if key is None or key.cloud != KIND or database_prefix(key) is None:
        raise _refuse("The key this resource token was given to is gone.")
    resource, mode = str(body.get("res", "")), str(body.get("mode", "Read"))
    _, link = resource_of(raw_path)
    grant = Grant(resource, mode)
    _allowed(grant, call.request.method, link)
    return CosmosCaller(key.id, database_prefix(key) or "", grant)


async def _aad(call: Call, token: str) -> CosmosCaller:
    try:
        claims = tokens.check(server_secret(call.settings), token, "azure", call.now)
    except tokens.TokenError as error:
        raise _refuse(str(error)) from None
    if claims.get("aud") != AUDIENCE:
        raise _refuse("The token is for another resource.")
    key_id = claims.get("key")
    key = await call.session.get(CloudKey, key_id) if isinstance(key_id, str) else None
    if key is None or key.cloud != KIND or database_prefix(key) is None:
        raise _refuse("The key this token was given to is gone.")
    return CosmosCaller(key.id, database_prefix(key) or "", None)


async def caller(call: Call) -> CosmosCaller:
    """The caller of a Cosmos call. A missing or unknown authorization is refused."""
    header = call.request.headers.get("authorization", "")
    parts = split_authorization(header) if header else {}
    kind = parts.get("type")
    if kind == "master":
        return await _master(call, parts, call.request.raw_path)
    if kind == "resource":
        return await _resource(call, parts.get("sig", ""), call.request.raw_path)
    if kind == "aad":
        return await _aad(call, parts.get("sig", ""))
    raise _refuse("The authorization header has no type of master, resource or aad.")


def seconds_asked(headers: Mapping[str, str]) -> int:
    try:
        return int(headers.get("x-ms-documentdb-expiry-seconds", DEFAULT_SECONDS))
    except ValueError:
        return DEFAULT_SECONDS
