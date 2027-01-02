"""Evaluates the expressions of a parsed Bigtable SQL query on one row, with SQL's three-valued
logic.

A value is a pair (kind, value): kind is BYTES, STRING, INT64, BOOL, TIMESTAMP or NULL. A row is
either a table row (its key and its latest cell of each column) or a named row (the output of a
logical view, by column name). Nothing here reads the database; the caller gives the rows.
"""

import base64
import binascii
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.cloud.call import Refused
from app.cloud.data.google_sql_parse import EPOCH, unbuilt

BYTES, STRING, INT64, BOOL, TIMESTAMP, NULL = (
    "BYTES",
    "STRING",
    "INT64",
    "BOOL",
    "TIMESTAMP",
    "NULL",
)
NULL_VALUE: tuple[str, Any] = (NULL, None)
INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1
MICRO = timedelta(microseconds=1)


def invalid(message: str) -> Refused:
    return Refused("INVALID_ARGUMENT", f"The query is not valid: {message}", 400)


@dataclass
class CellRow:
    """A table row: its key, and the latest visible value of each (family, qualifier)."""

    key: bytes
    cells: dict[tuple[str, bytes], tuple[str, Any]] = field(default_factory=dict)


@dataclass
class NamedRow:
    """An output row of a logical view, by column name."""

    values: dict[str, tuple[str, Any]] = field(default_factory=dict)


@dataclass
class Env:
    """The parameters of one execution: each name with its kind, and its value when bound."""

    kinds: dict[str, str] = field(default_factory=dict)
    values: dict[str, tuple[str, Any]] = field(default_factory=dict)


def value_from_json(value: Any) -> tuple[str, Any]:
    """A Bigtable Value in its JSON form, as (kind, value). An empty value is NULL."""
    if not isinstance(value, dict) or not value:
        return NULL_VALUE
    if "rawValue" in value or "bytesValue" in value:
        return BYTES, _b64(value.get("rawValue", value.get("bytesValue")))
    if "stringValue" in value:
        return STRING, str(value["stringValue"])
    if "intValue" in value:
        number = int(value["intValue"])
        if not INT64_MIN <= number <= INT64_MAX:
            raise invalid("an Int64 parameter is between -2^63 and 2^63-1.")
        return INT64, number
    if "boolValue" in value:
        return BOOL, bool(value["boolValue"])
    if "rawTimestampMicros" in value:
        return TIMESTAMP, int(value["rawTimestampMicros"])
    if "timestampValue" in value:
        return TIMESTAMP, _micros_of(str(value["timestampValue"]))
    raise unbuilt("This kind of parameter value")


def _b64(text: Any) -> bytes:
    try:
        return base64.b64decode(str(text), validate=True)
    except (binascii.Error, ValueError):
        raise invalid("a bytes value is base64.") from None


def _micros_of(text: str) -> int:
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise invalid("a timestamp is RFC 3339.") from None
    if moment.tzinfo is None:
        raise invalid("a timestamp is RFC 3339, with a time zone.")
    return (moment - EPOCH) // MICRO


def kind_of_type(type_json: Any) -> str:
    """The kind named by a Bigtable Type in JSON form, for a declared parameter type."""
    if not isinstance(type_json, dict):
        raise unbuilt("This parameter type")
    for key, kind in (
        ("bytesType", BYTES),
        ("stringType", STRING),
        ("int64Type", INT64),
        ("boolType", BOOL),
        ("timestampType", TIMESTAMP),
    ):
        if key in type_json:
            return kind
    raise unbuilt("This parameter type")


def as_bytes(value: tuple[str, Any]) -> bytes | None:
    kind, data = value
    if kind == BYTES:
        return data
    if kind == STRING:
        return data.encode()
    return None


def _compare(op: str, left: tuple[str, Any], right: tuple[str, Any]) -> tuple[str, Any]:
    if left[0] == NULL or right[0] == NULL:
        return NULL_VALUE
    if left[0] != right[0]:
        left_bytes, right_bytes = as_bytes(left), as_bytes(right)
        if left_bytes is None or right_bytes is None:
            raise invalid(f"cannot compare {left[0]} with {right[0]}.")
        left, right = (BYTES, left_bytes), (BYTES, right_bytes)
    a, b = left[1], right[1]
    result = {
        "=": a == b,
        "!=": a != b,
        "<": a < b,
        "<=": a <= b,
        ">": a > b,
        ">=": a >= b,
    }[op]
    return BOOL, result


def _truth(value: tuple[str, Any]) -> bool | None:
    if value[0] == NULL:
        return None
    if value[0] != BOOL:
        raise invalid("a condition is a boolean.")
    return value[1]


def _logic(op: str, left: tuple[str, Any], right: tuple[str, Any]) -> tuple[str, Any]:
    a, b = _truth(left), _truth(right)
    if op == "and":
        if a is False or b is False:
            return BOOL, False
        return NULL_VALUE if a is None or b is None else (BOOL, True)
    if a is True or b is True:
        return BOOL, True
    return NULL_VALUE if a is None or b is None else (BOOL, False)


def _cast_string(value: tuple[str, Any]) -> tuple[str, Any]:
    kind, data = value
    if kind == NULL:
        return NULL_VALUE
    if kind == STRING:
        return value
    if kind == BYTES:
        try:
            return STRING, data.decode("utf-8")
        except UnicodeDecodeError:
            raise invalid("the bytes are not UTF-8 text.") from None
    if kind == INT64:
        return STRING, str(data)
    if kind == BOOL:
        return STRING, "true" if data else "false"
    raise unbuilt(f"CAST of {kind} to STRING")


def evaluate(expr: tuple, row: Any, env: Env) -> tuple[str, Any]:
    tag = expr[0]
    if tag == "lit":
        return NULL_VALUE if expr[1] == NULL else (expr[1], expr[2])
    if tag == "param":
        if expr[1] not in env.values:
            raise invalid(f"the parameter @{expr[1]} has no value.")
        return env.values[expr[1]]
    if tag == "key":
        if isinstance(row, CellRow):
            return BYTES, row.key
        return _column(row, "_key")
    if tag == "cell":
        if not isinstance(row, CellRow):
            raise invalid("a family column is read from a table, not from a view.")
        found = row.cells.get((expr[1], expr[2]))
        return NULL_VALUE if found is None else found
    if tag == "ident":
        if isinstance(row, CellRow):
            raise invalid(f"{expr[1]} is not a column; use _key or family['qualifier'].")
        return _column(row, expr[1])
    if tag == "cast":
        return _cast_string(evaluate(expr[1], row, env))
    if tag == "cmp":
        return _compare(expr[1], evaluate(expr[2], row, env), evaluate(expr[3], row, env))
    if tag == "isnull":
        is_null = evaluate(expr[1], row, env)[0] == NULL
        return BOOL, (not is_null) if expr[2] else is_null
    if tag == "not":
        value = _truth(evaluate(expr[1], row, env))
        return NULL_VALUE if value is None else (BOOL, not value)
    if tag in ("and", "or"):
        return _logic(tag, evaluate(expr[1], row, env), evaluate(expr[2], row, env))
    raise unbuilt("This expression")


def _column(row: NamedRow, name: str) -> tuple[str, Any]:
    if name not in row.values:
        raise invalid(f"{name} is not a column of the view.")
    return row.values[name]


def keeps(where: tuple | None, row: Any, env: Env) -> bool:
    """Whether a row passes the WHERE clause. NULL does not pass, as in SQL."""
    if where is None:
        return True
    return _truth(evaluate(where, row, env)) is True


def static_kind(
    expr: tuple,
    env: Env,
    view_kinds: dict[str, str] | None,
    aggregates: frozenset[str] = frozenset(),
) -> str:
    """The kind of an expression's column, known before any row is read. A cell of an aggregate
    family (one of `aggregates`) is an Int64, and any other cell is bytes."""
    tag = expr[0]
    if tag == "lit":
        return BYTES if expr[1] == NULL else expr[1]
    if tag == "param":
        return env.kinds.get(expr[1], BYTES)
    if tag == "cell" and expr[1] in aggregates:
        return INT64
    if tag in ("key", "cell"):
        return BYTES
    if tag == "ident":
        if view_kinds is None:
            raise invalid(f"{expr[1]} is not a column; use _key or family['qualifier'].")
        if expr[1] not in view_kinds:
            raise invalid(f"{expr[1]} is not a column of the view.")
        return view_kinds[expr[1]]
    if tag == "cast":
        return STRING
    return BOOL
