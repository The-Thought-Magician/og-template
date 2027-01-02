"""Turns Borneo's NSON values into the JSON shapes the store keeps, and back.

The store keeps timestamps and binaries as text, and numbers as floats, as the JSON API does. The
client reads the same values as typed NSON: a TIMESTAMP comes back as a date, a BINARY as bytes,
a LONG as a long. The column type of the table decides which, so a value is always checked against
its column before it is stored, whichever way it came in.
"""

import base64
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.cloud.data.oracle_nson import Long, NsonError, Special
from app.cloud.data.oracle_shape import iso
from app.cloud.data.oracle_sql import TypeSpec


def to_json(value: Any) -> Any:
    """An NSON value as the JSON shape of the store. A JSON null and an empty value both become
    null, as the JSON API has no other form for them."""
    if value is None or isinstance(value, Special):
        return None
    if isinstance(value, (bool, str, float)):
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (bytes, bytearray)):
        return base64.b64encode(bytes(value)).decode()
    if isinstance(value, datetime):
        return iso(value)
    if isinstance(value, dict):
        return {key: to_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [to_json(item) for item in value]
    raise NsonError("A value in the message has no type the store can keep.")


def _timestamp(text: str) -> datetime:
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise NsonError("A stored timestamp is not a date.") from None
    # A text with no zone is UTC, as the NSON reader reads it; astimezone alone would use this
    # machine's local zone.
    return (when.replace(tzinfo=UTC) if when.tzinfo is None else when).astimezone(UTC)


def to_nson(value: Any, spec: TypeSpec | None) -> Any:
    """A stored JSON value as the typed NSON value its column says it is."""
    if value is None or spec is None:
        return value
    name = spec.name
    if name == "TIMESTAMP" and isinstance(value, str):
        return _timestamp(value)
    if name in ("BINARY", "FIXED_BINARY") and isinstance(value, str):
        return base64.b64decode(value)
    if name == "LONG" and isinstance(value, int) and not isinstance(value, bool):
        return Long(value)
    if name == "ARRAY" and isinstance(value, list):
        return [to_nson(item, spec.args[0]) for item in value]
    if name == "MAP" and isinstance(value, dict):
        return {key: to_nson(item, spec.args[0]) for key, item in value.items()}
    if name == "RECORD" and isinstance(value, dict):
        fields = dict(spec.args)
        return {key: to_nson(item, fields.get(key)) for key, item in value.items()}
    return value


def row_to_nson(value: dict[str, Any], types: dict[str, TypeSpec]) -> dict[str, Any]:
    """A whole stored row, with each column typed by the table's schema."""
    return {name: to_nson(item, types.get(name)) for name, item in value.items()}
