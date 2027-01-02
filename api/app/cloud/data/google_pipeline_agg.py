"""The aggregate functions of a Firestore pipeline's aggregate stage: one accumulator over the
values
of a group. An absent value is left out, as Firestore leaves it out; `count` with no argument counts
the documents of the group."""

from typing import Any

from app.cloud.call import Refused
from app.cloud.data import google_values as v
from app.cloud.data.google_pipeline_base import Stored, _body, _int, _kind, _num, _truth


def apply_aggregate(fn_name: str, values: list[Stored], count_all: int) -> Stored:
    """One accumulator over the values of a group. Absent values are left out, as Firestore does."""
    present = [x for x in values if x is not None]
    if fn_name == "count":
        return _int(count_all if not values else len(present))
    if fn_name == "count_if":
        return _int(sum(1 for x in present if _truth(x) is True))
    if fn_name == "count_distinct":
        return _int(len({v.sort_key(x) for x in present}))
    if fn_name == "sum":
        numbers = [_num(x) for x in present]
        numbers = [n for n in numbers if n is not None]
        if not numbers:
            return None
        if all(_kind(x) == "integerValue" for x in present):
            return _int(int(sum(int(_body(x)) for x in present)))
        return {"doubleValue": float(sum(numbers))}
    if fn_name == "average":
        numbers = [n for n in (_num(x) for x in present) if n is not None]
        return {"doubleValue": sum(numbers) / len(numbers)} if numbers else None
    if fn_name in ("minimum", "maximum"):
        if not present:
            return None
        pick = min if fn_name == "minimum" else max
        return pick(present, key=v.sort_key)
    if fn_name == "array_agg":
        return {"arrayValue": {"values": present}} if present else None
    if fn_name == "array_agg_distinct":
        seen: dict[Any, Stored] = {}
        for x in present:
            seen.setdefault(v.sort_key(x), x)
        return {"arrayValue": {"values": list(seen.values())}} if seen else None
    if fn_name == "first":
        return present[0] if present else None
    if fn_name == "last":
        return present[-1] if present else None
    raise Refused("UNIMPLEMENTED", f"The aggregate {fn_name} is not built on this server.", 501)


AGGREGATES = {
    "count",
    "count_if",
    "count_distinct",
    "sum",
    "average",
    "minimum",
    "maximum",
    "array_agg",
    "array_agg_distinct",
    "first",
    "last",
}
