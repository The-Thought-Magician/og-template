"""Google's JSON forms: names, times, durations, bytes, checksums, labels and resource shapes.

The text forms follow the proto3 JSON mapping. Where the facts file does not confirm a rule, the
rule here is the simplest one that the official client accepts, and the docs say so.
"""

import base64
import binascii
import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any

from app.cloud.call import Refused
from app.models import CloudSecret, CloudSecretVersion

PROJECT = re.compile(r"[A-Za-z0-9_.-]{1,255}")
NAME = re.compile(r"[A-Za-z0-9_-]{1,255}")
ALIAS = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,62}")
RESERVED_ALIASES = frozenset({"latest", "NEW"})
TIME = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})")
DURATION = re.compile(r"(\d+)(?:\.(\d{1,9}))?s")
# The facts file gives \p{Ll}\p{Lo} and \p{N}; \w covers letters and digits, and the hyphen is
# allowed as the official label rule has it.
LABEL_KEY = re.compile(r"[a-z][\w-]{0,62}")
LABEL_VALUE = re.compile(r"[\w-]{0,63}")
ANNOTATION_KEY = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,61}[A-Za-z0-9])?")
MAX_DATA = 64 * 1024
MAX_LABELS = 64
MAX_ALIASES = 50
MAX_ANNOTATION_BYTES = 16 * 1024
STATES = frozenset({"ENABLED", "DISABLED", "DESTROYED"})
SECRET_TYPES = frozenset(
    {
        "SECRET_TYPE_UNSPECIFIED",
        "CLOUD_SQL_DB_CREDENTIALS",
        "ACCESS_KEY",
        "CERTIFICATE",
        "OTHER_DB_CREDENTIALS",
        "OTHER",
    }
)
TYPE_URL = "type.googleapis.com/google.cloud.secretmanager.v1."


def _crc_table() -> list[int]:
    """Castagnoli's polynomial, reflected, as CRC32C is defined."""
    table = []
    for byte in range(256):
        value = byte
        for _ in range(8):
            value = (value >> 1) ^ 0x82F63B78 if value & 1 else value >> 1
        table.append(value)
    return table


_CRC_TABLE = _crc_table()


def bad(message: str) -> Refused:
    return Refused("INVALID_ARGUMENT", message, 400)


def denied(permission: str, resource: str) -> Refused:
    text = f"Permission '{permission}' denied for resource '{resource}' (or it may not exist)."
    return Refused("PERMISSION_DENIED", text, 403)


def missing(kind: str, name: str) -> Refused:
    return Refused("NOT_FOUND", f"{kind} [{name}] not found.", 404)


def unsupported(message: str) -> Refused:
    return Refused("UNIMPLEMENTED", message, 501)


def etag(*parts: object) -> str:
    """Changes when the resource changes, so a stale copy is refused."""
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()[:32]


def secret_etag(secret: CloudSecret) -> str:
    return etag("secret", secret.id, show_time(secret.updated_at))


def version_etag(version: CloudSecretVersion, state: str) -> str:
    return etag("version", version.id, state)


def parse_time(value: object, what: str) -> datetime:
    match = TIME.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise bad(f"{what} must be a time such as 2027-01-01T00:00:00Z.")
    head, fraction, zone = match.groups()
    text = head + (f".{fraction.ljust(6, '0')[:6]}" if fraction else "")
    text += "+00:00" if zone == "Z" else zone
    try:
        return datetime.fromisoformat(text).astimezone(UTC)
    except ValueError:
        raise bad(f"{what} is not a real date and time.") from None


def show_time(when: datetime) -> str:
    utc = when.astimezone(UTC)
    text = utc.strftime("%Y-%m-%dT%H:%M:%S")
    if utc.microsecond:
        text += f".{utc.microsecond:06d}"
    return text + "Z"


def parse_duration(value: object, what: str) -> int:
    """Nanoseconds, from a text such as "3600s" or "1.5s"."""
    match = DURATION.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise bad(f'{what} must be a duration in seconds, such as "3600s".')
    whole, fraction = match.groups()
    return int(whole) * 10**9 + int((fraction or "").ljust(9, "0"))


def show_duration(nanos: int) -> str:
    seconds, rest = divmod(nanos, 10**9)
    text = str(seconds)
    if rest:
        text += "." + f"{rest:09d}".rstrip("0")
    return text + "s"


def decode_data(value: object) -> bytes:
    """Standard or URL-safe base64, as the proto3 JSON mapping accepts."""
    if not isinstance(value, str):
        raise bad("payload.data must be base64 text.")
    try:
        if "-" in value or "_" in value:
            return base64.b64decode(value, altchars=b"-_", validate=True)
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise bad("payload.data is not valid base64.") from None


def encode_data(data: bytes) -> str:
    return base64.b64encode(data).decode()


def crc32c(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for byte in data:
        crc = _CRC_TABLE[(crc ^ byte) & 0xFF] ^ (crc >> 8)
    return crc ^ 0xFFFFFFFF


def _text_map(value: object, what: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(
        isinstance(key, str) and isinstance(item, str) for key, item in value.items()
    ):
        raise bad(f"{what} must map text to text.")
    return value


def labels_of(value: object) -> dict[str, str]:
    labels = _text_map(value, "labels")
    if len(labels) > MAX_LABELS:
        raise bad(f"A resource can have at most {MAX_LABELS} labels.")
    for key, item in labels.items():
        if not LABEL_KEY.fullmatch(key) or len(key.encode()) > 128:
            raise bad(f"The label key {key!r} is not valid.")
        if not LABEL_VALUE.fullmatch(item) or len(item.encode()) > 128:
            raise bad(f"The value of label {key!r} is not valid.")
    return labels


def annotations_of(value: object) -> dict[str, str]:
    notes = _text_map(value, "annotations")
    total = 0
    for key, item in notes.items():
        if not ANNOTATION_KEY.fullmatch(key) or len(key.encode()) > 128:
            raise bad(f"The annotation key {key!r} is not valid.")
        total += len(key.encode()) + len(item.encode())
    if total > MAX_ANNOTATION_BYTES:
        raise bad("The annotations are larger than 16 KiB.")
    return notes


def secret_json(secret: CloudSecret, name: str) -> dict[str, Any]:
    """The Secret as Google sends it. Values are never in it."""
    settings = secret.settings
    body: dict[str, Any] = {
        "name": name,
        "createTime": show_time(secret.created_at),
        "etag": secret_etag(secret),
        "state": "STATE_ACTIVE",
    }
    if secret.expires_at is not None:
        body["expireTime"] = show_time(secret.expires_at)
    for key, field in (("labels", "labels"), ("annotations", "annotations")):
        if settings.get(key):
            body[field] = settings[key]
    if "replication" in settings:
        body["replication"] = settings["replication"]
    if "version_destroy_ttl" in settings:
        body["versionDestroyTtl"] = show_duration(settings["version_destroy_ttl"])
    if settings.get("version_aliases"):
        body["versionAliases"] = {
            alias: f"{name}/versions/{number}"
            for alias, number in settings["version_aliases"].items()
        }
    if "secret_type" in settings:
        body["secretType"] = settings["secret_type"]
    return body


def version_state(version: CloudSecretVersion, now: datetime) -> str:
    """A delayed destroy that is due counts as destroyed, even before the loop clears the value."""
    due = _when(version.settings, "scheduled_destroy_time")
    if version.state == "DESTROYED" or (due is not None and due <= now):
        return "DESTROYED"
    return version.state


def version_json(version: CloudSecretVersion, name: str, now: datetime) -> dict[str, Any]:
    state = version_state(version, now)
    settings = version.settings
    body: dict[str, Any] = {
        "name": f"{name}/versions/{version.number}",
        "createTime": show_time(version.created_at),
        "state": state,
        "etag": version_etag(version, state),
        "replicationStatus": {"automatic": {}},
        "clientSpecifiedPayloadChecksum": bool(settings.get("client_checksum")),
    }
    scheduled = _when(settings, "scheduled_destroy_time")
    if state == "DESTROYED":
        destroyed = _when(settings, "destroy_time") or scheduled or version.created_at
        body["destroyTime"] = show_time(destroyed)
    elif scheduled is not None:
        body["scheduledDestroyTime"] = show_time(scheduled)
    return body


def _when(settings: dict[str, Any], key: str) -> datetime | None:
    text = settings.get(key)
    return None if text is None else datetime.fromisoformat(text)


def secret_record(secret: CloudSecret, name: str) -> dict[str, Any]:
    """What a filter may test on a secret, by the names the filter uses."""
    record: dict[str, Any] = {
        "name": name,
        "create_time": secret.created_at,
        "expire_time": secret.expires_at,
        "state": "STATE_ACTIVE",
    }
    for key in ("labels", "annotations"):
        for item, value in secret.settings.get(key, {}).items():
            record[f"{key}.{item}"] = value
    return record


def version_record(version: CloudSecretVersion, name: str, now: datetime) -> dict[str, Any]:
    return {
        "name": f"{name}/versions/{version.number}",
        "state": version_state(version, now),
        "create_time": version.created_at,
    }
