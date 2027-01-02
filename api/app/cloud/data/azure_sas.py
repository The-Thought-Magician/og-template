"""Shared access signatures (SAS) of one Table: a link signed with the account key that covers one
table, some of its calls, and maybe a key range.

The string to sign is the one the Azure Tables SDK writes (azure-data-tables 12.7.0,
`_table_shared_access_signature.py`): twelve fields joined by new lines, the canonical resource
`/table/{account}/{table in lower case}` among them. A link may name a stored access policy (`si`),
which then gives its permission and times. A link that names an IP range (`sip`) or https only
(`spr=https`) is refused: the request does not carry the client address or the scheme here.
"""

import base64
import hashlib
import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final
from urllib.parse import unquote

from app.cloud.data.azure_errors import Failure, table

TIME: Final = "%Y-%m-%dT%H:%M:%SZ"
PERMISSIONS: Final = frozenset("raud")
# The letter a call needs: read, add, update or delete.
LETTERS: Final = {"GET": "r", "POST": "a", "PUT": "u", "MERGE": "u", "PATCH": "u", "DELETE": "d"}
# The fields of the string to sign after the canonical resource.
AFTER: Final = ("si", "sip", "spr", "sv", "spk", "srk", "epk", "erk")
DENIED: Final = "AuthorizationFailure"


@dataclass(frozen=True)
class Grant:
    """What a verified link allows: a lower-case table name, letters, times and a key range."""

    table: str
    permissions: str
    start: datetime | None
    expiry: datetime
    low: tuple[bytes, bytes] | None
    high: tuple[bytes, bytes] | None

    def covers(self, key: tuple[str, str]) -> bool:
        """Whether an entity key lies in the range, bounds included, in UTF-8 byte order."""
        found = (key[0].encode(), key[1].encode())
        if self.low is not None and found < self.low:
            return False
        return self.high is None or found <= self.high


def _refuse(message: str, status: int = 403) -> Failure:
    return table(DENIED, message, status)


def query_values(query: str) -> dict[str, str]:
    """The query of a link, decoded one pair at a time. A plus sign stays a plus sign: it is
    part of a base64 signature, not a space."""
    values: dict[str, str] = {}
    for part in query.split("&"):
        if not part:
            continue
        name, _, value = part.partition("=")
        values[unquote(name)] = unquote(value)
    return values


def string_to_sign(account: str, table_name: str, values: dict[str, str]) -> str:
    resource = f"/table/{account}/{table_name.lower()}"
    head = [values.get("sp", ""), values.get("st", ""), values.get("se", ""), resource]
    tail = [values.get(name, "") for name in AFTER]
    return "\n".join(head + tail)


def verify(account: str, values: dict[str, str], key: bytes) -> None:
    """Checks the signature with the account key; a link without a table name is refused."""
    given = values.get("sig", "")
    table_name = values.get("tn", "")
    if not given or not table_name:
        raise _refuse("A link needs a signature and a table name.")
    text = string_to_sign(account, table_name, values)
    mac = base64.b64encode(hmac.new(key, text.encode(), hashlib.sha256).digest())
    # Bytes on both sides: compare_digest refuses a text with a non-ASCII character.
    if not hmac.compare_digest(mac, given.encode()):
        raise _refuse("Server failed to authenticate the request. Make sure the value is right.")


def _time(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.strptime(text, TIME).replace(tzinfo=UTC)
    except ValueError:
        raise _refuse(
            "A time in the link is not a UTC time of the form 2018-03-28T12:00:00Z."
        ) from None


def grant_of(values: dict[str, str], now: datetime, policy: dict[str, Any] | None) -> Grant:
    """The grant of a verified link at a time. `policy` is the stored access policy it names."""
    if values.get("sip"):
        raise _refuse("A link limited to an IP range is not accepted here.")
    if values.get("spr") == "https":
        raise _refuse("A link that allows only https is not accepted here.")
    if "si" in values and values["si"]:
        if policy is None:
            raise _refuse(
                "The access policy of the link is not one of the table's stored policies."
            )
        permissions = str(policy.get("permission", ""))
        start, expiry = _time(policy.get("start")), _time(policy.get("expiry"))
    else:
        permissions = values.get("sp", "")
        start, expiry = _time(values.get("st")), _time(values.get("se"))
    if not permissions or set(permissions) - PERMISSIONS:
        raise _refuse("The permission letters of a link are r, a, u and d.")
    if expiry is None:
        raise _refuse("A link needs an expiry time.")
    if start is not None and now < start:
        raise _refuse("The link is not valid yet.")
    if now > expiry:
        raise _refuse("The link has expired.")
    return Grant(
        table=values["tn"].lower(),
        permissions=permissions,
        start=start,
        expiry=expiry,
        low=_bound(values, "spk", "srk", lower=True),
        high=_bound(values, "epk", "erk", lower=False),
    )


def _bound(values: dict[str, str], pk: str, rk: str, lower: bool) -> tuple[bytes, bytes] | None:
    if pk not in values and rk not in values:
        return None
    if lower is False and (pk not in values or rk not in values):
        raise _refuse("An end of a key range needs both an end partition key and an end row key.")
    return (values.get(pk, "").encode(), values.get(rk, "").encode())


def allows(grant: Grant, method: str, table_name: str, key: tuple[str, str] | None) -> None:
    """Refuses a call the link does not cover: another table, another letter, or a key outside."""
    letter = LETTERS.get(method.upper())
    if letter is None or letter not in grant.permissions or table_name.lower() != grant.table:
        raise _refuse("This link does not allow this call on this table.")
    if key is not None and not grant.covers(key):
        raise _refuse("This link does not cover this entity.")
