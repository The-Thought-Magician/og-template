"""Sign-in of Table Storage: Shared Key with the account key, or a bearer token from our Entra
address.

The account key is the one the queue service uses, kept encrypted with CLOUD_SECRET. A key opens
tables only once it has a `tables` setting, and the setting's text is the table name prefix, where
"" means every name. A signature in the query is a shared access
signature (SAS), checked in `azure_sas`: it covers one table, some of its calls and maybe a key
range.
"""

import base64
import hashlib
import hmac
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Final
from urllib.parse import parse_qsl

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth, tokens
from app.cloud.auth import box, server_secret
from app.cloud.call import Call
from app.cloud.data import azure_sas
from app.cloud.data.azure_errors import Failure, table
from app.cloud.data.tables_azure import AzureTable
from app.config import Settings
from app.models import CloudKey

KIND: Final = "azure-storage"
SKEW: Final = timedelta(minutes=15)
SHARED_KEY = re.compile(r"SharedKey ([a-z0-9]{3,24}):(\S+)")
BEARER_AUDIENCE: Final = "https://storage.azure.com"


@dataclass(frozen=True)
class TableCaller:
    account: str
    # The name prefix this key may use; "" is every name.
    prefix: str
    # Set for a shared access signature: what that link covers. None for a Shared Key or a token.
    grant: azure_sas.Grant | None = None


def table_prefix(key: CloudKey) -> str | None:
    """The prefix of the key's tables, or None when tables are not switched on for it."""
    settings = key.settings or {}
    value = settings.get("tables")
    return value if isinstance(value, str) else None


def _refuse(message: str, status: int = 403) -> Failure:
    return table("AuthenticationFailed", message, status)


def _segments(raw_path: str) -> list[str]:
    return [part for part in raw_path.split("/") if part]


def _date_text(headers: Mapping[str, str]) -> str:
    return headers.get("x-ms-date") or headers.get("date") or ""


def _check_date(headers: Mapping[str, str], now: datetime) -> None:
    text = _date_text(headers)
    if not text:
        raise _refuse("The request has no x-ms-date header.")
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        raise _refuse("The request date is not a date.") from None
    if abs(now - when.astimezone(UTC)) > SKEW:
        raise _refuse("Server failed to authenticate the request: the date is too far away.")


def string_to_sign(
    method: str, raw_path: str, query: str, headers: dict[str, str], account: str
) -> str:
    """The Table string to sign: the verb, Content-MD5, Content-Type, the date and the resource
    with `comp` only. The x-ms headers are not signed, as the official clients sign them."""
    parts = [
        method,
        headers.get("content-md5", ""),
        headers.get("content-type", ""),
        _date_text(headers),
    ]
    resource = f"/{account}{raw_path}"
    comp = [value for name, value in parse_qsl(query, keep_blank_values=True) if name == "comp"]
    if comp:
        resource += f"?comp={comp[0]}"
    parts.append(resource)
    return "\n".join(parts)


def _verify(key: bytes, text: str, given: str) -> None:
    mac = hmac.new(key, text.encode(), hashlib.sha256).digest()
    # Bytes on both sides: compare_digest refuses a text with a non-ASCII character.
    if not hmac.compare_digest(base64.b64encode(mac), given.encode()):
        raise _refuse("Server failed to authenticate the request. Make sure the value is right.")


async def _key(session: AsyncSession, account: str) -> CloudKey:
    key = await session.get(CloudKey, account)
    if key is None or key.cloud != KIND:
        raise _refuse("The account is not known.")
    if table_prefix(key) is None:
        raise _refuse("Tables are not switched on for this account key.")
    return key


def _account_key(key: CloudKey, settings: Settings) -> bytes:
    if key.secret is None:
        raise _refuse("The account key is missing.")
    return box(server_secret(settings)).decrypt(key.secret)


async def _shared_key(call: Call, header: str) -> TableCaller:
    found = SHARED_KEY.fullmatch(header)
    if found is None:
        raise _refuse("The Authorization header is not a Shared Key.")
    account, given = found.groups()
    request = call.request
    if _segments(request.raw_path)[:1] != [account]:
        raise _refuse("The account in the path is not the one signed.")
    key = await _key(call.session, account)
    _check_date(request.headers, call.now)
    text = string_to_sign(
        request.method, request.raw_path, request.query, dict(request.headers), account
    )
    _verify(_account_key(key, call.settings), text, given)
    return TableCaller(key.id, table_prefix(key) or "")


async def _bearer(call: Call, token: str) -> TableCaller:
    try:
        claims = tokens.check(server_secret(call.settings), token, "azure", call.now)
    except tokens.TokenError as error:
        raise _refuse(str(error), 401) from None
    if claims.get("aud") != BEARER_AUDIENCE:
        raise _refuse("The token is for another resource.", 401)
    key_id = claims.get("key")
    key = await call.session.get(CloudKey, key_id) if isinstance(key_id, str) else None
    if key is None or key.cloud != KIND or table_prefix(key) is None:
        raise _refuse("The key this token was given to is gone.", 401)
    return TableCaller(key.id, table_prefix(key) or "")


async def caller(call: Call) -> TableCaller:
    """The table caller: a bearer token or a Shared Key. Anything else is refused."""
    token = auth.bearer(call.request.headers)
    if token is not None:
        found = await _bearer(call, token)
        # A token reads the account it was given for, so a call to another account's path is
        # refused.
        if _segments(call.request.raw_path)[:1] != [found.account]:
            raise _refuse("The token was given for another account than the one in the path.", 403)
        return found
    header = call.request.headers.get("authorization")
    if header is not None:
        return await _shared_key(call, header)
    if "sig" in azure_sas.query_values(call.request.query):
        return await _link(call)
    raise _refuse("No authentication was sent: use a Shared Key, a bearer token or a signed link.")


async def _link(call: Call) -> TableCaller:
    """A shared access signature: signed with the account key, then checked against its times,
    its access policy (`si`) and the table prefix of the key."""
    account = _segments(call.request.raw_path)[0]
    values = azure_sas.query_values(call.request.query)
    key = await _key(call.session, account)
    azure_sas.verify(account, values, _account_key(key, call.settings))
    prefix = table_prefix(key) or ""
    if not values.get("tn", "").startswith(prefix):
        raise _refuse("This key may not use that table.")
    policy = None
    if values.get("si"):
        row = await call.session.get(AzureTable, (account, values["tn"]))
        found = row.acl if row is not None else []
        policy = next((item for item in found if item.get("id") == values["si"]), None)
    grant = azure_sas.grant_of(values, call.now, policy)
    return TableCaller(key.id, prefix, grant)
