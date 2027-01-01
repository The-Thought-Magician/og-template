"""Reads the query and bodies of the Key Vault secret calls, checks them, and writes their JSON.

Every value is checked here before it is stored, so a bad one is refused in Key Vault's words.
"""

import json
import re
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urlencode

from starlette.responses import Response

from app.cloud.call import Call, Refused
from app.models import CloudSecretVersion

# The stable api-versions of the data plane, as the official client's enum lists them.
API_VERSIONS = frozenset(
    {"2026-04-01", "2025-07-01", "7.6", "7.5", "7.4", "7.3", "7.2", "7.1", "7.0"}
)
# Letters, digits and dashes. The length limit is not in the facts file; 127 is a guess.
NAME = re.compile(r"[0-9a-zA-Z-]{1,127}")
VALUE_LIMIT = 25 * 1024
TAG_COUNT = 15
TAG_TEXT = 512
CONTENT_TYPE_TEXT = 255
PAGE_DEFAULT = 25
PAGE_MAX = 25
RECOVERY_DAYS = 90
RECOVERY_LEVEL = "Recoverable+Purgeable"


def query(call: Call) -> dict[str, list[str]]:
    return parse_qs(call.request.query, keep_blank_values=True)


def one(params: dict[str, list[str]], key: str) -> str | None:
    values = params.get(key)
    return values[0] if values else None


def check_api_version(params: dict[str, list[str]]) -> None:
    if one(params, "api-version") not in API_VERSIONS:
        raise Refused("BadParameter", "The api-version is missing or not one this server knows.")


def page_size(params: dict[str, list[str]]) -> int:
    raw = one(params, "maxresults")
    if raw is None:
        return PAGE_DEFAULT
    if not raw.isdecimal() or not 1 <= int(raw) <= PAGE_MAX:
        raise Refused("BadArgument", f"maxresults must be from 1 to {PAGE_MAX}.")
    return int(raw)


def check_name(name: str) -> str:
    if NAME.fullmatch(name) is None:
        raise Refused(
            "BadParameter",
            "A secret name can use only letters, digits and dashes, up to 127 characters.",
        )
    return name


def read_object(raw: bytes) -> dict[str, Any]:
    try:
        data: object = json.loads(raw)
    except (ValueError, RecursionError):
        raise Refused("BadParameter", "The body is not JSON.") from None
    if not isinstance(data, dict):
        raise Refused("BadParameter", "The body must be a JSON object.")
    return data


def _text(value: object, what: str, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise Refused(
            "BadParameter", f"{what} must be text of at most {limit} characters, with no NUL."
        )
    return value


def _unix(value: object, what: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise Refused("BadParameter", f"{what} must be a whole number of seconds since 1970.")
    return value


def _tags(value: object) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > TAG_COUNT:
        raise Refused("BadParameter", f"tags must be an object of at most {TAG_COUNT} tags.")
    for key, text in value.items():
        _text(key, "A tag name", TAG_TEXT)
        _text(text, "A tag value", TAG_TEXT)
    return dict(value)


def changes(data: dict[str, Any]) -> dict[str, Any]:
    """The settings a body gives, checked. Only the ones the body names are in the result."""
    attributes = data.get("attributes")
    if attributes is None:
        attributes = {}
    if not isinstance(attributes, dict):
        raise Refused("BadParameter", "attributes must be a JSON object.")
    out: dict[str, Any] = {}
    if "enabled" in attributes:
        if not isinstance(attributes["enabled"], bool):
            raise Refused("BadParameter", "enabled must be true or false.")
        out["enabled"] = attributes["enabled"]
    for key in ("nbf", "exp"):
        if key in attributes:
            out[key] = _unix(attributes[key], key)
    if "contentType" in data:
        content = data["contentType"]
        out["content_type"] = (
            None if content is None else _text(content, "contentType", CONTENT_TYPE_TEXT)
        )
    if "tags" in data:
        out["tags"] = _tags(data["tags"])
    return out


def new_value(data: dict[str, Any]) -> str:
    value = data.get("value")
    if not isinstance(value, str):
        raise Refused("BadParameter", "value is required and must be text.")
    if "\x00" in value or len(value.encode()) > VALUE_LIMIT:
        raise Refused("BadParameter", "The value is longer than 25 KB or holds a NUL character.")
    return value


def fresh(now: datetime) -> dict[str, Any]:
    """The settings of a new version before the body changes them."""
    return {
        "enabled": True,
        "nbf": None,
        "exp": None,
        "content_type": None,
        "tags": {},
        "updated": unix(now),
    }


def unix(when: datetime) -> int:
    return int(when.timestamp())


def _attributes(settings: dict[str, Any], created: datetime) -> dict[str, Any]:
    out: dict[str, Any] = {
        "enabled": settings["enabled"],
        "created": unix(created),
        "updated": settings["updated"],
        "recoverableDays": RECOVERY_DAYS,
        "recoveryLevel": RECOVERY_LEVEL,
    }
    for key in ("nbf", "exp"):
        if settings[key] is not None:
            out[key] = settings[key]
    return out


def _common(identifier: str, version: CloudSecretVersion) -> dict[str, Any]:
    settings = version.settings
    out: dict[str, Any] = {
        "id": identifier,
        "attributes": _attributes(settings, version.created_at),
        "tags": settings["tags"],
        "managed": False,
    }
    if settings["content_type"] is not None:
        out["contentType"] = settings["content_type"]
    return out


def bundle(base: str, name: str, version: CloudSecretVersion, value: str | None) -> dict[str, Any]:
    """A SecretBundle. `value` is left out when the caller may not read it now."""
    out = _common(f"{base}/secrets/{name}/{version.name}", version)
    if value is not None:
        out["value"] = value
    return out


def item(base: str, name: str, version: CloudSecretVersion, versioned: bool) -> dict[str, Any]:
    """A SecretItem, which has no value. A version's item carries its version in the id."""
    identifier = f"{base}/secrets/{name}/{version.name}" if versioned else f"{base}/secrets/{name}"
    return _common(identifier, version)


def deleted_bundle(
    base: str, name: str, version: CloudSecretVersion, deleted: datetime, purge: datetime
) -> dict[str, Any]:
    """A DeletedSecretBundle. Its value is left out: a deleted secret cannot be read."""
    out = _common(f"{base}/secrets/{name}/{version.name}", version)
    return out | _deleted_times(base, name, deleted, purge)


def deleted_item(
    base: str, name: str, version: CloudSecretVersion, deleted: datetime, purge: datetime
) -> dict[str, Any]:
    out = _common(f"{base}/secrets/{name}", version)
    return out | _deleted_times(base, name, deleted, purge)


def _deleted_times(base: str, name: str, deleted: datetime, purge: datetime) -> dict[str, Any]:
    return {
        "recoveryId": f"{base}/deletedsecrets/{name}",
        "deletedDate": unix(deleted),
        "scheduledPurgeDate": unix(purge),
    }


def next_link(base: str, path: str, api_version: str | None, size: int, token: str) -> str:
    """The address of the next page. The client sends it back as it is, with its own api-version."""
    query_text = urlencode(
        {"api-version": api_version or "", "maxresults": size, "$skiptoken": token}
    )
    return f"{base}{path}?{query_text}"


def reply(data: dict[str, Any], status: int = 200) -> Response:
    return Response(json.dumps(data), status, media_type="application/json")
