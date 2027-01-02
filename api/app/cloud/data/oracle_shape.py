"""Shapes of Oracle NoSQL's JSON calls: the bodies it reads, the objects it writes, and the checks
that a column value must pass. Field names are the SDK's (camelCase), from `oci.nosql.models`."""

import base64
import binascii
import json
import math
from datetime import UTC, datetime
from typing import Any

from app.cloud.call import Refused
from app.cloud.data.oracle_sql import ColumnDef, TypeSpec, type_text
from app.cloud.data.tables_oracle import NosqlIndex, NosqlRow, NosqlTable, NosqlWorkRequest

TABLE_ID_PREFIX = "ocid1.nosqltable.oc1.."
INT32 = range(-(2**31), 2**31)
INT64 = range(-(2**63), 2**63)
# Not confirmed: the longest time to live the cloud allows. Longer ones would overflow a date.
MAX_TTL_DAYS = 36_500


def invalid(message: str) -> Refused:
    return Refused("InvalidParameter", message, 400)


def body_of(raw: bytes) -> dict[str, Any]:
    """A JSON object, or a refusal in the cloud's words."""
    try:
        data = json.loads(raw or b"{}")
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise invalid("The request body is not valid JSON.") from None
    if not isinstance(data, dict):
        raise invalid("The request body must be a JSON object.")
    return data


def text_of(body: dict[str, Any], name: str, *, required: bool = True) -> str | None:
    value = body.get(name)
    if value is None:
        if required:
            raise invalid(f"{name} is required.")
        return None
    if not isinstance(value, str) or not value:
        raise invalid(f"{name} must be a non-empty string.")
    return _text(value)


def days_of(value: Any) -> int | None:
    """A time to live in whole days, or none. Anything longer than the limit is refused."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_TTL_DAYS:
        raise invalid(f"A time to live is a whole number of days from 0 to {MAX_TTL_DAYS}.")
    return value


def tags_of(value: Any, *, defined: bool) -> dict[str, Any]:
    """Freeform tags are text to text. Defined tags are a namespace to such a map, with any JSON."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise invalid("Tags must be a JSON object.")
    groups = list(value.items()) if defined else [("", value)]
    for namespace, tags in groups:
        if defined:
            _text(namespace)
        if not isinstance(tags, dict):
            raise invalid("Tags must be a JSON object.")
        for key, item in tags.items():
            _text(key)
            if defined:
                plain_json(item)
            else:
                _text(item)
    return value


def whole_of(body: dict[str, Any], name: str, low: int, high: int) -> int | None:
    value = body.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise invalid(f"{name} must be a whole number from {low} to {high}.")
    return value


def iso(when: datetime | None) -> str | None:
    if when is None:
        return None
    # A time with no zone is UTC, not this machine's local time.
    utc = when.replace(tzinfo=UTC) if when.tzinfo is None else when
    return utc.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def timestamp_of(value: Any) -> datetime:
    """A TIMESTAMP value read as a UTC time. Text with no zone is UTC; text that is not a date
    is refused."""
    if not isinstance(value, str):
        raise invalid("A TIMESTAMP value must be a date in text.")
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise invalid("A TIMESTAMP value must be a date in text.") from None
    return (when.replace(tzinfo=UTC) if when.tzinfo is None else when).astimezone(UTC)


def etag_of(row: NosqlTable | NosqlRow) -> str:
    """Changes with each write to the object, so an `if-match` from an older read is refused."""
    if isinstance(row, NosqlRow):
        return f"row-{row.version}"
    return f"table-{iso(row.updated_at)}"


def table_json(table: NosqlTable, *, with_schema: bool) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": table.id,
        "name": table.name,
        "compartmentId": table.compartment_id,
        "timeCreated": iso(table.created_at),
        "timeUpdated": iso(table.updated_at),
        "tableLimits": table.limits,
        "lifecycleState": table.lifecycle_state,
        "isAutoReclaimable": False,
        "schemaState": "MUTABLE",
        "isMultiRegion": False,
        "freeformTags": table.freeform_tags,
        "definedTags": table.defined_tags,
        "systemTags": {},
    }
    if with_schema:
        schema = table.schema
        columns = [
            {"name": c["name"], "type": c["type"], "isNullable": c["isNullable"]}
            for c in schema.get("columns", [])
        ]
        body["schema"] = {
            "columns": columns,
            "primaryKey": schema.get("primary", []),
            "shardKey": schema.get("shard", []),
            "ttl": schema.get("ttl_days"),
        }
        body["ddlStatement"] = table.ddl
        body["replicas"] = []
    return body


def index_json(index: NosqlIndex, table: NosqlTable) -> dict[str, Any]:
    return {
        "name": index.name,
        "compartmentId": table.compartment_id,
        "tableName": table.name,
        "tableId": table.id,
        "keys": index.keys,
        "lifecycleState": index.lifecycle_state,
    }


def work_json(work: NosqlWorkRequest) -> dict[str, Any]:
    done = work.status in ("SUCCEEDED", "FAILED", "CANCELED")
    return {
        "id": work.id,
        "operationType": work.operation,
        "status": work.status,
        "compartmentId": work.compartment_id,
        # The table's name is kept for the visibility check of a key, and is not shown.
        "resources": [{k: v for k, v in r.items() if k != "tableName"} for r in work.resources],
        "percentComplete": 100.0 if done else 0.0,
        "timeAccepted": iso(work.accepted_at),
        "timeFinished": iso(work.finished_at),
    }


def key_values(pairs: list[str], columns: dict[str, TypeSpec]) -> dict[str, Any]:
    """Reads `column:value` pairs from a query string, each value typed by its column."""
    values: dict[str, Any] = {}
    for pair in pairs:
        name, sep, text = pair.partition(":")
        if not sep or name not in columns:
            raise invalid("A key must be column:value for a column of the primary key.")
        if name in values:
            raise invalid(f"The key names {name} twice.")
        values[name] = check_value(columns[name], _from_text(text, columns[name]), nullable=False)
    return values


def _from_text(text: str, spec: TypeSpec) -> Any:
    if spec.name in ("INTEGER", "LONG"):
        return _number_text(text, int)
    if spec.name in ("NUMBER", "FLOAT", "DOUBLE"):
        return _number_text(text, float)
    if spec.name == "BOOLEAN":
        if text not in ("true", "false"):
            raise invalid("A boolean key value is true or false.")
        return text == "true"
    if spec.name in ("STRING", "ENUM", "TIMESTAMP", "BINARY", "FIXED_BINARY"):
        return text
    raise invalid("That column type cannot be a key value in a query string.")


def _number_text(text: str, kind: type) -> int | float:
    try:
        return kind(text)
    except ValueError:
        raise invalid("A numeric key value is not a number.") from None


def check_value(spec: TypeSpec, value: Any, *, nullable: bool = True) -> Any:
    """Returns the value as stored, or refuses it in the cloud's words. Nulls are allowed only
    where the column is nullable."""
    if value is None:
        if not nullable:
            raise invalid("A key column cannot be null.")
        return None
    name = spec.name
    if name == "JSON":
        return plain_json(value)
    if name in ("INTEGER", "LONG"):
        limit = INT32 if name == "INTEGER" else INT64
        if isinstance(value, bool) or not isinstance(value, int) or value not in limit:
            raise invalid(f"A {name} value must be a whole number in its range.")
        return value
    if name in ("NUMBER", "FLOAT", "DOUBLE"):
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise invalid(f"A {name} value must be a number.")
        try:
            # Stored as a float, so that 5 and 5.0 are the same key.
            number = float(value)
        except OverflowError:
            raise invalid(f"A {name} value is too big.") from None
        return _finite(number)
    if name == "STRING":
        return _text(value)
    if name == "BOOLEAN":
        if not isinstance(value, bool):
            raise invalid("A BOOLEAN value must be true or false.")
        return value
    if name in ("BINARY", "FIXED_BINARY"):
        return _binary(value, spec)
    if name == "TIMESTAMP":
        return timestamp_of(value).isoformat().replace("+00:00", "Z")
    if name == "ENUM":
        if value not in spec.args:
            raise invalid("An ENUM value is not one of the values of its column.")
        return value
    if name == "ARRAY":
        if not isinstance(value, list):
            raise invalid("An ARRAY value must be a JSON array.")
        return [check_value(spec.args[0], item, nullable=True) for item in value]
    if name == "MAP":
        if not isinstance(value, dict):
            raise invalid("A MAP value must be a JSON object.")
        return {_text(key): check_value(spec.args[0], item) for key, item in value.items()}
    # The parser reads no other type name, so RECORD is the last one.
    return _record(spec, value)


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise invalid("A string value must be a JSON string.")
    if "\x00" in value:
        raise invalid("A string value cannot hold a NUL character.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise invalid("A string value holds a character that is not valid text.") from None
    return value


def _finite(number: float) -> float:
    if not math.isfinite(number):
        raise invalid("A number must be finite.")
    return number


def plain_json(value: Any) -> Any:
    """A JSON value as Postgres keeps it: no NUL or lone surrogate in any text, no NaN or
    infinity."""
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            _text(item)
        elif isinstance(item, float):
            _finite(item)
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, dict):
            for key, part in item.items():
                _text(key)
                pending.append(part)
    return value


def _binary(value: Any, spec: TypeSpec) -> str:
    try:
        raw = base64.b64decode(_text(value), validate=True)
    except (binascii.Error, ValueError):
        raise invalid("A binary value must be base64 text.") from None
    if spec.name == "FIXED_BINARY" and spec.args and len(raw) != spec.args[0]:
        raise invalid("A FIXED_BINARY value has the wrong length.")
    return base64.b64encode(raw).decode()


def _record(spec: TypeSpec, value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise invalid("A RECORD value must be a JSON object.")
    fields = dict(spec.args)
    unknown = set(value) - set(fields)
    if unknown:
        raise invalid("A RECORD value has a field its type does not have.")
    return {name: check_value(kind, value.get(name)) for name, kind in fields.items()}


def stored_column(column: ColumnDef) -> dict[str, Any]:
    """A column as the table's schema keeps it. Its type is written as text and read back by
    `type_of`, so the stored form and the DDL cannot drift apart."""
    return {
        "name": column.name,
        "type": type_text(column.type),
        "isNullable": column.nullable,
        "hasDefault": column.has_default,
        "default": column.default,
    }
