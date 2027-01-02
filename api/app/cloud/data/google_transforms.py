"""Firestore field transforms: increments, maxima and minima, array edits and server times.

A transform changes the fields of one document in place, and gives the result of each one, in
the order of the transforms.
"""

import copy
from typing import Any

from app.cloud.call import Refused
from app.cloud.data import google_values as v
from app.cloud.data.google_filter import field_path, stored_at


def put_at(fields: dict[str, Any], segments: list[str], value: dict[str, Any]) -> None:
    node = fields
    for segment in segments[:-1]:
        child = node.get(segment)
        if not isinstance(child, dict) or "mapValue" not in child:
            child = {"mapValue": {"fields": {}}}
            node[segment] = child
        node = child["mapValue"]["fields"]
    node[segments[-1]] = value


def _number_sum(current: dict[str, Any] | None, operand: dict[str, Any]) -> dict[str, Any]:
    left = v.number_of(current) if current else None
    right = v.number_of(operand)
    if left is None or right is None:
        return operand
    if current is not None and "integerValue" in current and "integerValue" in operand:
        return v.stored(
            {"integerValue": int(current["integerValue"]) + int(operand["integerValue"])}
        )
    return {"doubleValue": left + right}


def _extreme(
    current: dict[str, Any] | None, operand: dict[str, Any], keep_larger: bool
) -> dict[str, Any]:
    if current is None or v.type_rank(current) != v.type_rank(operand):
        return operand
    larger = v.sort_key(operand) > v.sort_key(current)
    return operand if larger == keep_larger else current


def _array_items(value: dict[str, Any] | None) -> list[dict[str, Any]]:
    if value is None or "arrayValue" not in value:
        return []
    return list(value["arrayValue"].get("values", []))


def _elements(spec: Any) -> list[Any]:
    """The values of an array transform: an object whose values are a list."""
    values = spec.get("values", []) if isinstance(spec, dict) else None
    if not isinstance(values, list):
        raise Refused("INVALID_ARGUMENT", "An array transform holds a list of values.", 400)
    return values


def apply_transforms(
    fields: dict[str, Any], name: str, transforms: list[dict[str, Any]], now: Any
) -> list[dict[str, Any]]:
    """Runs each field transform on the fields, in order, and returns each one's result."""
    results: list[dict[str, Any]] = []
    for transform in transforms:
        segments = field_path(transform.get("fieldPath"))
        current = stored_at(fields, name, segments)
        if "setToServerValue" in transform:
            if transform["setToServerValue"] != "REQUEST_TIME":
                raise Refused("INVALID_ARGUMENT", "The only server value is REQUEST_TIME.", 400)
            value = {"timestampValue": v.time_text(now)}
        elif "increment" in transform:
            value = _number_sum(current, v.stored(transform["increment"]))
        elif "maximum" in transform or "minimum" in transform:
            keep_larger = "maximum" in transform
            operand = v.stored(transform.get("maximum" if keep_larger else "minimum"))
            value = _extreme(current, operand, keep_larger)
        elif "appendMissingElements" in transform:
            items = _array_items(current)
            keys = {v.sort_key(item) for item in items}
            for extra in _elements(transform["appendMissingElements"]):
                stored_extra = v.stored(extra)
                if v.sort_key(stored_extra) not in keys:
                    items.append(stored_extra)
                    keys.add(v.sort_key(stored_extra))
            value = {"arrayValue": {"values": items}}
            results.append({"nullValue": None})
            put_at(fields, segments, value)
            continue
        elif "removeAllFromArray" in transform:
            drop = {v.sort_key(v.stored(x)) for x in _elements(transform["removeAllFromArray"])}
            items = [item for item in _array_items(current) if v.sort_key(item) not in drop]
            value = {"arrayValue": {"values": items}}
            results.append({"nullValue": None})
            put_at(fields, segments, value)
            continue
        else:
            raise Refused("INVALID_ARGUMENT", "A field transform is known and has its value.", 400)
        put_at(fields, segments, value)
        results.append(copy.deepcopy(value))
    return results
