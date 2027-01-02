"""Firestore values in the JSON form the API sends: checked, kept in one normal form, and sorted.

A stored value has the JSON form with the same keys as the API, so that the answers are read
straight from the rows. Integers are strings, bytes are base64, times have microseconds and a Z.
Special doubles (NaN and the infinities) are kept as their text, because JSON has no NaN.
"""

import base64
import binascii
import json
import math
import re
from datetime import UTC, datetime
from typing import Any

from app.cloud.call import Refused

# Firestore's own limit is 1 MiB minus 4 bytes for the document (facts file, S1).
MAX_DOCUMENT_BYTES = 1_048_572
MAX_DEPTH = 20
MAX_FIELD_NAME_BYTES = 1500
INT64 = (-(2**63), 2**63 - 1)
TIME = re.compile(
    r"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})", re.IGNORECASE
)
SPECIAL = {"NaN": math.nan, "Infinity": math.inf, "-Infinity": -math.inf}
# The types that a stored value may hold, in the order Firestore sorts them.
RANK = {
    "nullValue": 0,
    "booleanValue": 1,
    "integerValue": 2,
    "doubleValue": 2,
    "timestampValue": 3,
    "stringValue": 4,
    "bytesValue": 5,
    "referenceValue": 6,
    "geoPointValue": 7,
    "arrayValue": 8,
    "mapValue": 9,
}


def bad(message: str) -> Refused:
    return Refused("INVALID_ARGUMENT", message, 400)


def b64(text: Any) -> bytes:
    """The bytes of a base64 text, standard or URL-safe, with or without padding."""
    if not isinstance(text, str):
        raise bad("A bytes value is base64 text.")
    cleaned = text.replace("-", "+").replace("_", "/").rstrip("=")
    try:
        return base64.b64decode(cleaned + "=" * (-len(cleaned) % 4), validate=True)
    except (binascii.Error, ValueError):
        raise bad("A bytes value is not valid base64.") from None


def b64_text(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def micros_of(text: Any) -> datetime:
    """An RFC 3339 time, kept to the microsecond and in UTC."""
    found = TIME.fullmatch(text) if isinstance(text, str) else None
    if found is None:
        raise bad("A time is RFC 3339, such as 2026-01-01T00:00:00.5Z.")
    date, clock, fraction, zone = found.groups()
    micro = int((fraction or "0")[:6].ljust(6, "0"))
    offset = zone.upper()
    if offset == "Z":
        offset = "+00:00"
    try:
        base = datetime.fromisoformat(f"{date}T{clock}{offset}")
    except ValueError:
        # A date that does not exist (February 30) or an offset of a day or more: a client's
        # mistake, refused as a 400 rather than a 500.
        raise bad("A time is RFC 3339, such as 2026-01-01T00:00:00.5Z.") from None
    return base.replace(microsecond=micro).astimezone(UTC)


def time_text(value: datetime) -> str:
    """A stored time, with six digits of fraction and a Z."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S") + f".{value.microsecond:06d}Z"


def _int(value: Any) -> str:
    if isinstance(value, bool | float):
        raise bad("An integer value is a string of digits.")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise bad("An integer value is a string of digits.") from None
    if not INT64[0] <= number <= INT64[1]:
        raise bad("An integer value must fit in 64 bits.")
    return str(number)


def _double(value: Any) -> float | str:
    if isinstance(value, str) and value in SPECIAL:
        return value
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise bad("A double value is a number, or NaN, Infinity or -Infinity.")
    number = float(value)
    # JSON cannot hold NaN or an infinity as a number, so they are kept as their text.
    if math.isnan(number):
        return "NaN"
    if math.isinf(number):
        return "Infinity" if number > 0 else "-Infinity"
    return number


def _geo(value: Any) -> dict[str, float]:
    if not isinstance(value, dict):
        raise bad("A geo point has a latitude and a longitude.")
    lat, lng = value.get("latitude", 0), value.get("longitude", 0)
    if not all(isinstance(n, int | float) and not isinstance(n, bool) for n in (lat, lng)):
        raise bad("A geo point has a latitude and a longitude.")
    lat, lng = float(lat), float(lng)
    if not -90 <= lat <= 90 or not -180 <= lng <= 180:
        raise bad("A latitude is -90 to 90 and a longitude is -180 to 180.")
    return {"latitude": lat, "longitude": lng}


def stored(value: Any, depth: int = 0) -> dict[str, Any]:
    """One value in its stored form. Refuses what a document may not hold, such as a function."""
    if depth > MAX_DEPTH:
        raise bad("Maps and arrays may nest at most 20 levels deep.")
    if not isinstance(value, dict) or len(value) != 1:
        raise bad("A value holds exactly one type.")
    ((kind, body),) = value.items()
    if kind not in RANK:
        raise bad("Only the stored value types are kept in a document.")
    if kind == "nullValue":
        return {"nullValue": None}
    if kind == "booleanValue":
        if not isinstance(body, bool):
            raise bad("A boolean value is true or false.")
        return {kind: body}
    if kind == "integerValue":
        return {kind: _int(body)}
    if kind == "doubleValue":
        return {kind: _double(body)}
    if kind == "timestampValue":
        return {kind: time_text(micros_of(body))}
    if kind == "stringValue":
        if not isinstance(body, str):
            raise bad("A string value is text.")
        return {kind: body}
    if kind == "bytesValue":
        return {kind: b64_text(b64(body))}
    if kind == "referenceValue":
        if not isinstance(body, str) or not body.startswith("projects/"):
            raise bad("A reference value is a document path, projects/.../documents/...")
        return {kind: body}
    if kind == "geoPointValue":
        return {kind: _geo(body)}
    if kind == "arrayValue":
        items = _body_of(body).get("values", [])
        if not isinstance(items, list):
            raise bad("An array value is a list of values.")
        return {kind: {"values": [stored(item, depth + 1) for item in items]}}
    return {kind: {"fields": stored_fields(_body_of(body).get("fields", {}), depth + 1)}}


def _body_of(body: Any) -> dict[str, Any]:
    """The body of a map or an array value: an object, or nothing at all."""
    if body is None:
        return {}
    if not isinstance(body, dict):
        raise bad("A map or array value is an object.")
    return body


def stored_fields(fields: Any, depth: int = 0) -> dict[str, Any]:
    """A map of fields in its stored form, with the field names checked."""
    if not isinstance(fields, dict):
        raise bad("Fields are a map from a name to a value.")
    out: dict[str, Any] = {}
    for name, value in fields.items():
        if not name or len(name.encode()) > MAX_FIELD_NAME_BYTES:
            raise bad("A field name is 1 to 1,500 bytes.")
        if any(mark in name for mark in ".[]*`/"):
            raise bad("A field name may not hold a dot, bracket, star, backquote or slash.")
        out[name] = stored(value, depth)
    return out


def document_size(name: str, fields: dict[str, Any]) -> int:
    return len(name.encode()) + len(json.dumps(fields, separators=(",", ":")).encode())


def check_size(name: str, fields: dict[str, Any]) -> None:
    if document_size(name, fields) > MAX_DOCUMENT_BYTES:
        raise Refused("INVALID_ARGUMENT", "The document is larger than 1 MiB.", 400)


def _number(stored_value: dict[str, Any]) -> float:
    kind, body = next(iter(stored_value.items()))
    if kind == "integerValue":
        return float(body)
    return float(SPECIAL.get(body, body)) if isinstance(body, str) else float(body)


def sort_key(stored_value: dict[str, Any]) -> tuple[Any, ...]:
    """A key whose order is Firestore's order of values. Equal values have equal keys."""
    kind, body = next(iter(stored_value.items()))
    rank = RANK[kind]
    if kind == "nullValue":
        return (rank,)
    if kind == "booleanValue":
        return (rank, int(body))
    if kind in ("integerValue", "doubleValue"):
        number = _number(stored_value)
        return (rank, 0, 0.0) if math.isnan(number) else (rank, 1, number)
    if kind == "timestampValue":
        return (rank, body)
    if kind == "stringValue":
        return (rank, body.encode())
    if kind == "bytesValue":
        return (rank, b64(body))
    if kind == "referenceValue":
        return (rank, tuple(body.split("/")))
    if kind == "geoPointValue":
        return (rank, body["latitude"], body["longitude"])
    if kind == "arrayValue":
        return (rank, tuple(sort_key(item) for item in body.get("values", [])))
    fields = body.get("fields", {})
    return (rank, tuple((key.encode(), sort_key(fields[key])) for key in sorted(fields)))


def type_rank(stored_value: dict[str, Any]) -> int:
    return RANK[next(iter(stored_value))]


def number_of(stored_value: dict[str, Any]) -> float | None:
    """The number of an integer or double value, or None for any other type."""
    kind = next(iter(stored_value))
    if kind not in ("integerValue", "doubleValue"):
        return None
    return _number(stored_value)
