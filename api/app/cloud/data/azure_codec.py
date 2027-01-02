"""The entity form of Table Storage: the JSON a client sends, and the typed values kept in Postgres.

A property's type comes from its `Name@odata.type` annotation. Without one, a JSON string is a
String, a boolean a Boolean, and a whole number in the Int32 range an Int32. Every other number is
a Double. Stored values keep the wire form, so a value reads back with the type it went in with.
Null properties are not stored, as the service does not store them.
"""

import base64
import binascii
import math
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from app.cloud.data.azure_errors import Failure, table

STRING: Final = "Edm.String"
INT32: Final = "Edm.Int32"
INT64: Final = "Edm.Int64"
DOUBLE: Final = "Edm.Double"
BOOLEAN: Final = "Edm.Boolean"
DATETIME: Final = "Edm.DateTime"
GUID: Final = "Edm.Guid"
BINARY: Final = "Edm.Binary"
TYPES: Final = frozenset({STRING, INT32, INT64, DOUBLE, BOOLEAN, DATETIME, GUID, BINARY})
# The types a plain JSON value reads as, so they need no annotation on the way out.
PLAIN: Final = frozenset({STRING, INT32, BOOLEAN})
SYSTEM: Final = ("PartitionKey", "RowKey", "Timestamp")
KEY_LIMIT: Final = 1024
NAME_LIMIT: Final = 255
PROPERTY_LIMIT: Final = 255
ENTITY_BYTES: Final = 1024 * 1024
INT32_RANGE: Final = (-(2**31), 2**31 - 1)
INT64_RANGE: Final = (-(2**63), 2**63 - 1)
INT64_TEXT = re.compile(r"-?\d{1,19}")
NAN_TEXTS: Final = {"NaN": math.nan, "Infinity": math.inf, "-Infinity": -math.inf}
STAMP_FORMAT: Final = "%Y-%m-%dT%H:%M:%S.%fZ"
Stored = dict[str, list[Any]]


def _refuse(message: str) -> Failure:
    return table("InvalidInput", message, 400)


def stamp_text(stamp: datetime) -> str:
    return stamp.astimezone(UTC).strftime(STAMP_FORMAT)


def etag_of(stamp: datetime) -> str:
    """The ETag of an entity: it changes with every write, because the stamp does."""
    return f"W/\"datetime'{stamp_text(stamp)}'\""


def next_stamp(previous: datetime | None, now: datetime) -> datetime:
    """The server's Timestamp of a write. It is always later than the one before, so an ETag
    never repeats for the same entity, even for two writes in one microsecond."""
    current = now.astimezone(UTC)
    if previous is None or current > previous:
        return current
    return previous + timedelta(microseconds=1)


def parse_stamp(text: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise _refuse("A DateTime property is not a date.") from None
    if parsed.tzinfo is None:
        raise _refuse("A DateTime property needs a time zone.")
    return parsed.astimezone(UTC)


def normal(type_name: str, value: Any) -> Any:
    """Checks a value against its type and returns the form that is stored."""
    if type_name == STRING:
        if not isinstance(value, str):
            raise _refuse("A String property is not text.")
        return value
    if type_name == INT32:
        if isinstance(value, bool) or not isinstance(value, int):
            raise _refuse("An Int32 property is not a whole number.")
        if not INT32_RANGE[0] <= value <= INT32_RANGE[1]:
            raise _refuse("An Int32 property is out of range; use Edm.Int64.")
        return value
    if type_name == INT64:
        text = str(value)
        if not isinstance(value, str | int) or not INT64_TEXT.fullmatch(text):
            raise _refuse("An Int64 property is not a whole number in text.")
        if not INT64_RANGE[0] <= int(text) <= INT64_RANGE[1]:
            raise _refuse("An Int64 property is out of range.")
        return str(int(text))
    if type_name == DOUBLE:
        if isinstance(value, str) and value in NAN_TEXTS:
            return value
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise _refuse("A Double property is not a number.")
        return float(value)
    if type_name == BOOLEAN:
        if not isinstance(value, bool):
            raise _refuse("A Boolean property is not true or false.")
        return value
    if type_name == DATETIME:
        if not isinstance(value, str):
            raise _refuse("A DateTime property is not text.")
        return stamp_text(parse_stamp(value))
    if type_name == GUID:
        try:
            return str(uuid.UUID(str(value)))
        except ValueError:
            raise _refuse("A Guid property is not a GUID.") from None
    if not isinstance(value, str):
        raise _refuse("A Binary property is not base64 text.")
    try:
        return base64.b64encode(base64.b64decode(value, validate=True)).decode()
    except (binascii.Error, ValueError):
        raise _refuse("A Binary property is not base64 text.") from None


def _plain_type(value: Any) -> str | None:
    if isinstance(value, bool):
        return BOOLEAN
    if isinstance(value, str):
        return STRING
    if isinstance(value, int):
        return INT32 if INT32_RANGE[0] <= value <= INT32_RANGE[1] else None
    if isinstance(value, float):
        return DOUBLE
    return None


def _property(name: str, value: Any, annotated: str | None) -> list[Any]:
    if annotated is not None:
        if annotated not in TYPES:
            raise _refuse(f"The type {annotated} is not one the tables keep.")
        return [annotated, normal(annotated, value)]
    kind = _plain_type(value)
    if kind is None:
        if isinstance(value, int) and not isinstance(value, bool):
            raise _refuse(f"The number in {name} needs the type Edm.Int64.")
        raise _refuse(f"The property {name} holds a value a table cannot keep.")
    return [kind, normal(kind, value)]


def to_stored(body: Any) -> tuple[str, str, Stored]:
    """The keys and the typed properties of an entity, from its JSON object."""
    if not isinstance(body, dict):
        raise _refuse("The entity is not a JSON object.")
    keys = []
    for name in ("PartitionKey", "RowKey"):
        value = body.get(name)
        if not isinstance(value, str):
            raise _refuse(f"The entity needs a {name} of text.")
        if len(value.encode()) > KEY_LIMIT:
            raise _refuse(f"The {name} is longer than 1024 characters.")
        keys.append(value)
    props: Stored = {}
    for name, value in body.items():
        if name in SYSTEM or name.endswith("@odata.type") or value is None:
            continue
        if len(name) > NAME_LIMIT:
            raise _refuse("A property name is longer than 255 characters.")
        annotated = body.get(f"{name}@odata.type")
        props[name] = _property(name, value, annotated if isinstance(annotated, str) else None)
    if len(props) + len(SYSTEM) > PROPERTY_LIMIT:
        raise _refuse("An entity has more than 255 properties.")
    size = sum(len(name) + len(str(kind)) + len(str(val)) for name, (kind, val) in props.items())
    if size + len(keys[0]) + len(keys[1]) > ENTITY_BYTES:
        raise _refuse("The entity is larger than 1 MiB.")
    return keys[0], keys[1], props


def typed(pair: list[Any]) -> Any:
    """The Python value of a stored property, for filters and comparisons."""
    kind, value = pair
    if kind == INT64:
        return int(value)
    if kind == DOUBLE:
        return NAN_TEXTS[value] if isinstance(value, str) else float(value)
    if kind == DATETIME:
        return parse_stamp(value)
    if kind == BINARY:
        return base64.b64decode(value)
    return value


def to_wire(
    partition: str, row: str, stamp: datetime, props: Stored, extra: list[str] | None = None
) -> dict[str, Any]:
    """The JSON object of an entity. `extra` names the properties to send, when a select is set."""
    body: dict[str, Any] = {
        "odata.etag": etag_of(stamp),
        "PartitionKey": partition,
        "RowKey": row,
        "Timestamp": stamp_text(stamp),
        "Timestamp@odata.type": DATETIME,
    }
    for name, (kind, value) in props.items():
        if extra is not None and name not in extra:
            continue
        body[name] = value
        if kind not in PLAIN:
            body[f"{name}@odata.type"] = kind
    return body


def select_of(values: list[str]) -> list[str]:
    """The names of a $select, with the system names always sent."""
    return [*SYSTEM, *values]
