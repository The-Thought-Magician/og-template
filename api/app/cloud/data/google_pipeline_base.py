"""Helpers of the pipeline expressions: the typed values a function reads and gives.

A value is the stored form of google_values. An absent value is None. Each helper reads one kind
of value, and gives None when the value has another kind.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.cloud.call import Refused
from app.cloud.data import google_values as v

Stored = dict[str, Any] | None
TYPE_NAMES = {
    "nullValue": "null",
    "booleanValue": "boolean",
    "integerValue": "int64",
    "doubleValue": "float64",
    "timestampValue": "timestamp",
    "stringValue": "string",
    "bytesValue": "bytes",
    "referenceValue": "reference",
    "geoPointValue": "geo_point",
    "arrayValue": "array",
    "mapValue": "map",
    "vectorValue": "vector",
}


@dataclass
class Env:
    """What an expression may read besides the document: the call's clock, and the variables
    a `let` stage or an array function bound. A variable is a stored value, or None when absent."""

    now: datetime | None = None
    variables: dict[str, Stored] = field(default_factory=dict)


UNIT_MICROS = {
    "microsecond": 1,
    "millisecond": 1_000,
    "second": 1_000_000,
    "minute": 60_000_000,
    "hour": 3_600_000_000,
    "day": 86_400_000_000,
}


def bad(message: str) -> Refused:
    return Refused("INVALID_ARGUMENT", message, 400)


def _kind(value: dict[str, Any]) -> str:
    return next(iter(value))


def _body(value: dict[str, Any]) -> Any:
    return value[_kind(value)]


def _bool(flag: bool) -> dict[str, Any]:
    return {"booleanValue": flag}


def _int(number: int) -> dict[str, Any]:
    if not -(2**63) <= number < 2**63:
        return {"doubleValue": float(number)}
    return {"integerValue": str(number)}


def _num(value: Stored) -> float | None:
    return v.number_of(value) if value is not None else None


def _str(value: Stored) -> str | None:
    if value is None or _kind(value) != "stringValue":
        return None
    return _body(value)


def _same(left: Stored, right: Stored) -> bool | None:
    """Equality of two values; None when either is absent. Numbers of either kind are equal."""
    if left is None or right is None:
        return None
    if v.type_rank(left) != v.type_rank(right):
        return False
    return v.sort_key(left) == v.sort_key(right)


def _order(left: Stored, right: Stored) -> int | None:
    """-1, 0 or 1 for two values of one type; None for absent or for two different types."""
    if left is None or right is None or v.type_rank(left) != v.type_rank(right):
        return None
    left_key, right_key = v.sort_key(left), v.sort_key(right)
    return (left_key > right_key) - (left_key < right_key)


def _truth(value: Stored) -> bool | None:
    if value is None or _kind(value) != "booleanValue":
        return None
    return bool(_body(value))
