"""The older condition forms of DynamoDB (Expected, KeyConditions, QueryFilter, ScanFilter and
AttributeUpdates), turned into the same trees and actions that the expressions give.

A legacy value is written straight into the tree as ("const", value), so it needs no reference in
ExpressionAttributeValues. Each legacy form names top-level attributes only.
"""

from typing import Any

from app.cloud.call import Refused
from app.cloud.data.amazon_expr import invalid

Legacy = dict[str, Any]
COMPARE = {"EQ": "=", "NE": "<>", "LE": "<=", "LT": "<", "GE": ">=", "GT": ">"}


def _path(attr: str) -> tuple[Any, ...]:
    return ("path", (("name", attr),))


def _values(entry: Legacy, key: str) -> list[Any]:
    values = entry.get(key)
    if not isinstance(values, list):
        raise invalid(f"One or more parameter values were invalid: {key} must be a list")
    return values


def _pair(values: list[Any]) -> tuple[Any, Any]:
    """The two bounds of a BETWEEN; any other count is refused, not unpacked by chance."""
    if len(values) != 2:
        raise invalid("One or more parameter values were invalid: BETWEEN needs two values")
    return values[0], values[1]


def _one(entry: Legacy, key: str) -> Any:
    values = _values(entry, key)
    if len(values) != 1:
        raise invalid("One or more parameter values were invalid: Invalid number of arguments")
    return ("const", values[0])


def _combine(nodes: list[tuple[Any, ...]], operator: str) -> tuple[Any, ...] | None:
    if not nodes:
        return None
    node = nodes[0]
    for nxt in nodes[1:]:
        node = (operator.lower(), node, nxt)
    return node


def _operator(entry: Legacy, attr: str) -> tuple[Any, ...]:
    """One attribute's test in an Expected or ScanFilter entry."""
    operator = entry.get("ComparisonOperator")
    if operator is None:
        if "Exists" in entry:
            if not isinstance(entry["Exists"], bool):
                raise invalid("Exists must be a boolean")
            name = "attribute_exists" if entry["Exists"] else "attribute_not_exists"
            return ("fn", name, [_path(attr)])
        return ("cmp", "=", _path(attr), ("const", entry.get("Value")))
    if operator in COMPARE:
        return ("cmp", COMPARE[operator], _path(attr), _one(entry, "AttributeValueList"))
    if operator == "IN":
        return ("in", _path(attr), [("const", v) for v in _values(entry, "AttributeValueList")])
    if operator == "BETWEEN":
        low, high = _pair(_values(entry, "AttributeValueList"))
        return ("between", _path(attr), ("const", low), ("const", high))
    if operator == "NULL":
        return ("fn", "attribute_not_exists", [_path(attr)])
    if operator == "NOT_NULL":
        return ("fn", "attribute_exists", [_path(attr)])
    if operator == "BEGINS_WITH":
        return ("fn", "begins_with", [_path(attr), _one(entry, "AttributeValueList")])
    if operator == "CONTAINS":
        return ("fn", "contains", [_path(attr), _one(entry, "AttributeValueList")])
    if operator == "NOT_CONTAINS":
        return ("not", ("fn", "contains", [_path(attr), _one(entry, "AttributeValueList")]))
    raise invalid(f"Unknown ComparisonOperator {operator}")


def _joiner(request: Legacy) -> str:
    operator = request.get("ConditionalOperator", "AND")
    if operator not in ("AND", "OR"):
        raise invalid("ConditionalOperator must be AND or OR")
    return operator


def expected(request: Legacy) -> tuple[Any, ...] | None:
    """Expected: every attribute must meet its test (AND), or any one of them (OR)."""
    entries = request.get("Expected") or {}
    nodes = [_operator(entry, attr) for attr, entry in entries.items()]
    return _combine(nodes, _joiner(request))


def scan_filter(request: Legacy, key: str = "ScanFilter") -> tuple[Any, ...] | None:
    """ScanFilter (for Scan) and QueryFilter (for Query) have the same shape."""
    entries = request.get(key) or {}
    nodes = [_operator(entry, attr) for attr, entry in entries.items()]
    return _combine(nodes, _joiner(request))


def key_conditions(request: Legacy) -> tuple[Any, ...] | None:
    """KeyConditions: each key attribute's test, always joined by AND."""
    entries = request.get("KeyConditions") or {}
    nodes: list[tuple[Any, ...]] = []
    for attr, entry in entries.items():
        operator = entry.get("ComparisonOperator")
        values = _values(entry, "AttributeValueList")
        if operator == "EQ":
            nodes.append(("cmp", "=", _path(attr), ("const", _only(values))))
        elif operator in COMPARE:
            nodes.append(("cmp", COMPARE[operator], _path(attr), ("const", _only(values))))
        elif operator == "BEGINS_WITH":
            nodes.append(("fn", "begins_with", [_path(attr), ("const", _only(values))]))
        elif operator == "BETWEEN":
            low, high = _pair(values)
            nodes.append(("between", _path(attr), ("const", low), ("const", high)))
        else:
            raise invalid(f"Query key condition not supported: {operator}")
    return _combine(nodes, "AND")


def _only(values: list[Any]) -> Any:
    if len(values) != 1:
        raise invalid("One or more parameter values were invalid: Invalid number of arguments")
    return values[0]


def attribute_updates(request: Legacy) -> list[tuple[str, Any, Any]]:
    """AttributeUpdates as the same action triples that UpdateExpression gives."""
    actions: list[tuple[str, Any, Any]] = []
    for attr, entry in (request.get("AttributeUpdates") or {}).items():
        action = entry.get("Action", "PUT")
        target = _path(attr)
        has_value = "Value" in entry
        if action == "PUT":
            if not has_value:
                raise invalid("Only PUT with a Value is supported for AttributeUpdates")
            actions.append(("SET", target, ("const", entry["Value"])))
        elif action == "DELETE":
            if has_value:
                actions.append(("DELETE", target, ("const", entry["Value"])))
            else:
                actions.append(("REMOVE", target, None))
        elif action == "ADD":
            if not has_value:
                raise invalid("ADD needs a Value")
            actions.append(("ADD", target, ("const", entry["Value"])))
        else:
            raise Refused("ValidationException", f"Unknown AttributeUpdates action {action}", 400)
    return actions
