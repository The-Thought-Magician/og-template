"""Aggregate column families of Bigtable: Sum, Max and Min over Int64 inputs.

A family whose value type is an aggregate keeps one state per cell. AddToCell adds one input to the
state, and MergeToCell merges a state into it; both use the same rule for the kind of the family.
A SetCell into such a family is refused, because the cell is changed only by those two mutations.

HyperLogLog++ families and the ordered-code Int64 encoding are refused here: their byte formats are
not confirmed (see docs/cloud/data-google.md, "Not confirmed"). The state of a Sum is the sum
wrapped to 64 bits; the cloud's own overflow rule is not confirmed.
"""

from typing import Any

from app.cloud.call import Refused
from app.cloud.data import google_names as n
from app.cloud.data.google_bt_numbers import whole
from app.cloud.data.google_values import b64

KINDS = ("sum", "max", "min")
INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1
INT64_ENCODING = {"int64Type": {"encoding": {"bigEndianBytes": {}}}}


def _unbuilt(what: str) -> Refused:
    return Refused("UNIMPLEMENTED", f"{what} is not built on this server.", 501)


def aggregate_kind(spec: Any) -> str | None:
    """The aggregate kind of a stored family (sum, max or min), or None for a raw family."""
    if not isinstance(spec, dict):
        return None
    agg = (spec.get("valueType") or {}).get("aggregateType")
    if not isinstance(agg, dict):
        return None
    return next((kind for kind in KINDS if kind in agg), None)


def check_value_type(value_type: Any) -> dict[str, Any]:
    """The value type of a new family, checked and kept in its full form. Only an Int64 Sum, Max
    or Min is built; the state type is the same Int64 as the input."""
    if not isinstance(value_type, dict) or "aggregateType" not in value_type:
        raise n.bad("Only an aggregate value type is supported.")
    agg = value_type.get("aggregateType")
    if not isinstance(agg, dict):
        raise n.bad("An aggregate value type names its aggregator.")
    if "hllppUniqueCount" in agg:
        raise _unbuilt("HyperLogLog++ aggregate families (their sketch format is not confirmed)")
    kinds = [kind for kind in KINDS if kind in agg]
    if len(kinds) != 1:
        raise n.bad("An aggregate is exactly one of sum, max or min.")
    encoding = ((agg.get("inputType") or {}).get("int64Type") or {}).get("encoding")
    if not isinstance(encoding, dict):
        raise n.bad("An aggregate input is Int64 with a full encoding.")
    if "orderedCodeBytes" in encoding:
        raise _unbuilt("The ordered-code Int64 encoding (its byte format is not confirmed)")
    if "bigEndianBytes" not in encoding:
        raise n.bad("An aggregate input is Int64 with a full encoding.")
    return {
        "aggregateType": {
            kinds[0]: {},
            "inputType": dict(INT64_ENCODING),
            "stateType": dict(INT64_ENCODING),
        }
    }


def _raw(value: Any, what: str) -> bytes:
    if not isinstance(value, dict) or "rawValue" not in value:
        raise n.bad(f"The {what} is a raw value.")
    return b64(value["rawValue"])


def _micros(value: Any, granularity: str) -> int:
    if not isinstance(value, dict):
        raise n.bad("The timestamp is a raw timestamp in microseconds.")
    # Zero is the proto3 default, so the JSON of the official clients leaves it out.
    ts = whole(value.get("rawTimestampMicros", 0), "rawTimestampMicros")
    if ts < 0:
        raise n.bad("A timestamp is not negative.")
    if granularity == "MILLIS" and ts % 1000:
        raise n.bad("A timestamp must match the table's granularity, milliseconds here.")
    return ts


def _int64(value: Any, merge: bool) -> int | None:
    """The input of an AddToCell, or the state of a MergeToCell. A NULL merge has no effect."""
    if isinstance(value, dict) and "intValue" in value:
        number = whole(value["intValue"], "intValue")
        if not INT64_MIN <= number <= INT64_MAX:
            raise n.bad("An Int64 input is between -2^63 and 2^63-1.")
        return number
    if merge and not value:
        return None
    raise n.bad("An aggregate input is an Int64 value.")


def mutation_parts(
    kind_name: str, body: dict[str, Any], families: dict[str, Any], granularity: str
) -> tuple[str, bytes, int, int | None]:
    """The checked family, qualifier, timestamp and number of an AddToCell or MergeToCell."""
    family = body.get("familyName", "")
    if aggregate_kind(families.get(family)) is None:
        raise n.bad(f"{family} is not an aggregate family, so it takes no {kind_name}.")
    qualifier = _raw(body.get("columnQualifier"), "column qualifier")
    ts = _micros(body.get("timestamp"), granularity)
    merge = kind_name == "mergeToCell"
    return family, qualifier, ts, _int64(body.get("input") or {}, merge)


def combine(kind: str, old: bytes | None, amount: int) -> bytes:
    """The new state of a cell: the old state with one more input, by the family's rule."""
    old_number = (
        int.from_bytes(old, "big", signed=True) if old is not None and len(old) == 8 else None
    )
    if old_number is None:
        total = amount
    elif kind == "sum":
        total = old_number + amount
    elif kind == "max":
        total = max(old_number, amount)
    else:
        total = min(old_number, amount)
    total = ((total + 2**63) % 2**64) - 2**63
    return total.to_bytes(8, "big", signed=True)
