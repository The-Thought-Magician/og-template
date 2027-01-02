"""Checks and parsing of Oracle's SQL calls: bodies, OCIDs, names, numbers, paging and refusals.

Every refusal is a `Refused` with Oracle's code and one plain sentence, so the official client
shows the same error the cloud would show. Values from a client never reach SQL, a shell line or a
file path: a name is text of bounded length, and an ACL rule or a parameter is matched against a
list.
"""

import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl

from app.cloud.call import Refused

MAX_NAME = 255
MAX_TEXT = 4096
LIMIT_DEFAULT = 50
LIMIT_MAX = 1000
TAGS_MAX = 64
PASSWORD_MIN = 12
PASSWORD_MAX = 30
DB_NAME = re.compile(r"[A-Za-z][A-Za-z0-9]{0,13}")
HASH = re.compile(r"[0-9a-f]{64}")
# The ACL rules we take, one token each. Passwords (`>`, `<`), hashes typed in a rule (`#`) and
# selectors (`(`) are left out: users come through their own calls, not through a rule string.
ACL_TOKEN = re.compile(
    r"on|off|allkeys|allchannels|allcommands|nocommands|resetkeys|resetchannels|reset"
    r"|[+-][@A-Za-z0-9|_-]+|~[^\s<>#!()]*|&[^\s<>#!()]*|%(?:RW|R|W)?~[^\s<>#!()]*"
)
# The engine versions we run: Valkey only. Redis versions are refused with a sentence.
ENGINE_VERSIONS = ("VALKEY_7_2", "VALKEY_8_1", "VALKEY_9_2")
REDIS_VERSIONS = ("REDIS_7_0", "V7_0_5")
LIFECYCLE = ("ACTIVE", "CREATING", "UPDATING", "DELETING", "DELETED", "FAILED")
# The Valkey parameters of a config set, with the kind of value each takes. The real cloud's
# list is larger, so a key outside this one is refused with the sentence below.
PARAMETER_KINDS = {
    "maxmemory-policy": (
        "allkeys-lru",
        "allkeys-lfu",
        "allkeys-random",
        "volatile-lru",
        "volatile-lfu",
        "volatile-random",
        "volatile-ttl",
        "noeviction",
    ),
    "timeout": (0, 86400),
    "maxclients": (1, 10000),
}
PARAMETER_DEFAULTS = {"maxmemory-policy": "noeviction", "timeout": "0", "maxclients": "10000"}
KINDS = {
    "autonomous": "ocid1.autonomousdatabase.oc1..",
    "cluster": "ocid1.rediscluster.oc1..",
    "user": "ocid1.ocicacheuser.oc1..",
    "config": "ocid1.ocicacheconfigset.oc1..",
    "default": "ocid1.ocicachedefaultconfigset.oc1..",
    "backup": "ocid1.autonomousdatabasebackup.oc1..",
    "work": "ocid1.workrequest.oc1..",
}
MISSING = Refused(
    "NotAuthorizedOrNotFound",
    "Either the resource does not exist or you are not authorized to see it.",
    404,
)


def invalid(message: str) -> Refused:
    return Refused("InvalidParameter", message, 400)


def unbuilt(message: str) -> Refused:
    return Refused("MethodNotImplemented", message, 501)


def ocid(kind: str, number: int) -> str:
    return f"{KINDS[kind]}{number:x}"


def row_number(kind: str, value: str) -> int:
    """The row number in an OCID of this kind. Any other text is not one of ours."""
    prefix = KINDS[kind]
    if not value.startswith(prefix):
        raise MISSING
    digits = value[len(prefix) :]
    if not re.fullmatch(r"[0-9a-f]{1,15}", digits):
        raise MISSING
    return int(digits, 16)


def query_of(query_string: str) -> dict[str, str]:
    """The query string as a dict. A name sent twice keeps its last value."""
    return dict(parse_qsl(query_string, keep_blank_values=True))


def body_of(raw: bytes) -> dict[str, Any]:
    """The body as a JSON object. An empty body is an empty object."""
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        raise invalid("The body is not JSON.") from None
    if not isinstance(data, dict):
        raise invalid("The body must be a JSON object.")
    return data


def text(
    values: Mapping[str, Any], key: str, *, required: bool = False, limit: int = MAX_NAME
) -> str | None:
    value = values.get(key)
    if value is None:
        if required:
            raise invalid(f"{key} is required.")
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
        raise invalid(f"{key} must be text of 1 to {limit} characters.")
    return value


def integer(
    values: Mapping[str, Any], key: str, low: int, high: int, *, required: bool = False
) -> int | None:
    value = values.get(key)
    if value is None:
        if required:
            raise invalid(f"{key} is required.")
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise invalid(f"{key} must be a whole number from {low} to {high}.")
    return value


def number(values: Mapping[str, Any], key: str, low: float, high: float) -> float | None:
    value = values.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise invalid(f"{key} must be a number from {low} to {high}.")
    return float(value)


def flag(values: Mapping[str, Any], key: str) -> bool | None:
    value = values.get(key)
    if value is None or isinstance(value, bool):
        return value
    raise invalid(f"{key} must be true or false.")


def pick(value: str | None, allowed: tuple[str, ...], key: str) -> str | None:
    if value is None or value in allowed:
        return value
    raise invalid(f"{key} must be one of: {', '.join(allowed)}.")


def tags(values: Mapping[str, Any], key: str) -> dict[str, Any]:
    value = values.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > TAGS_MAX:
        raise invalid(f"{key} must be an object of at most {TAGS_MAX} tags.")
    return value


def hashes(values: Mapping[str, Any], key: str) -> list[str]:
    value = values.get(key)
    if not isinstance(value, list) or not 1 <= len(value) <= 2:
        raise invalid(f"{key} must hold one or two password hashes.")
    for item in value:
        if not isinstance(item, str) or not HASH.fullmatch(item):
            raise invalid("A password hash must be 64 lower-case hexadecimal characters.")
    return list(value)


def timestamp(when: datetime | None) -> str | None:
    """RFC 3339 in UTC with milliseconds and a trailing Z, the form the official clients read."""
    if when is None:
        return None
    return when.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def limit_of(query: Mapping[str, str]) -> int:
    raw = query.get("limit")
    if raw is None:
        return LIMIT_DEFAULT
    if not raw.isdigit() or not 1 <= int(raw) <= LIMIT_MAX:
        raise invalid(f"limit must be a whole number from 1 to {LIMIT_MAX}.")
    return int(raw)


def engine_version(values: Mapping[str, Any], *, required: bool) -> str | None:
    """A VALKEY engine version we run. A REDIS version is refused with a sentence."""
    value = text(values, "softwareVersion", required=required)
    if value is None:
        return None
    if value in REDIS_VERSIONS:
        raise unbuilt("Redis is not run on this server, so use a VALKEY version.")
    return pick(value, ENGINE_VERSIONS, "softwareVersion")


def refuse_listed(values: Mapping[str, Any], table: Mapping[str, str]) -> None:
    """Refuses the first key of `table` that the body sends, with the sentence it maps to."""
    for key, message in table.items():
        if values.get(key) is not None:
            raise unbuilt(message)


def password_ok(password: str, db_name: str) -> str:
    """Length and mix, and no admin or database name in it. The real cloud's rules are Not
    confirmed."""
    if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
        raise invalid(f"adminPassword must be {PASSWORD_MIN} to {PASSWORD_MAX} characters.")
    if not (
        any(c.isupper() for c in password)
        and any(c.islower() for c in password)
        and any(c.isdigit() for c in password)
    ):
        raise invalid(
            "adminPassword must hold an upper-case letter, a lower-case letter and a digit."
        )
    lowered = password.lower()
    if "admin" in lowered or db_name.lower() in lowered:
        raise invalid("adminPassword may not contain admin or the database name.")
    return password


def acl_ok(acl: str) -> str:
    for token in acl.split():
        if not ACL_TOKEN.fullmatch(token):
            raise invalid("One rule of aclString is not one this server accepts.")
    return acl


def parameter_ok(key: str, value: object) -> str:
    """A parameter's value as text, if the key is one we take and the value fits it."""
    kind = PARAMETER_KINDS.get(key)
    if kind is None:
        raise invalid("configKey is not a parameter this server takes.")
    if isinstance(kind[0], str):
        if value not in kind:
            raise invalid(f"{key} must be one of the values the cloud lists.")
        return str(value)
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).isdigit():
        raise invalid(f"{key} must be a whole number.")
    if not kind[0] <= int(value) <= kind[1]:
        raise invalid(f"{key} must be from {kind[0]} to {kind[1]}.")
    return str(int(value))


def config_items(values: Mapping[str, Any]) -> dict[str, str]:
    """The parameters of a config set's configurationDetails, as key and value text."""
    details = values.get("configurationDetails")
    if details is None:
        return {}
    items = details.get("items") if isinstance(details, dict) else None
    if not isinstance(items, list) or len(items) > len(PARAMETER_KINDS):
        raise invalid("configurationDetails must hold a list of items, one for each parameter.")
    parsed: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("configKey"), str):
            raise invalid("Each item needs a configKey.")
        parsed[item["configKey"]] = parameter_ok(item["configKey"], item.get("configValue"))
    return parsed


def page_digest(query: Mapping[str, str]) -> str:
    """What a page token is bound to: the filters, but not the page or the limit."""
    kept = {key: value for key, value in sorted(query.items()) if key not in ("page", "limit")}
    return json.dumps(kept, sort_keys=True)
