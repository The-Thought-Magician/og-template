"""Firestore query filters: a filter tree, run on the stored fields of one document.

The tree is read from the JSON form, and its depth and size are checked before it runs. A field
path is `a.b` with backquotes allowed; `__name__` is the document's own path.
"""

from typing import Any

from app.cloud.call import Refused
from app.cloud.data import google_values as v

MAX_DEPTH = 20
MAX_FILTERS = 100
FIELD_OPS = {
    "LESS_THAN",
    "LESS_THAN_OR_EQUAL",
    "GREATER_THAN",
    "GREATER_THAN_OR_EQUAL",
    "EQUAL",
    "NOT_EQUAL",
    "ARRAY_CONTAINS",
    "IN",
    "ARRAY_CONTAINS_ANY",
    "NOT_IN",
}
UNARY_OPS = {"IS_NAN", "IS_NULL", "IS_NOT_NAN", "IS_NOT_NULL"}


def bad(message: str) -> Refused:
    return Refused("INVALID_ARGUMENT", message, 400)


def field_path(text: Any) -> list[str]:
    """Splits `a.b` and `` `a.b`.c `` into its segments. Backquoted segments may hold dots."""
    if not isinstance(text, str) or not text:
        raise bad("A field path is a name, or names joined by dots.")
    parts: list[str] = []
    current, quoted = "", False
    for char in text:
        if char == "`":
            quoted = not quoted
        elif char == "." and not quoted:
            parts.append(current)
            current = ""
        else:
            current += char
    if quoted:
        raise bad("A field path has an unclosed backquote.")
    parts.append(current)
    if any(not part for part in parts):
        raise bad("A field path has an empty name.")
    return parts


def stored_at(fields: dict[str, Any], name: str, path: list[str]) -> dict[str, Any] | None:
    """The stored value at a path, or None when the document has no such field."""
    if path == ["__name__"]:
        return {"referenceValue": name}
    node: dict[str, Any] = {"mapValue": {"fields": fields}}
    for segment in path:
        body = node.get("mapValue")
        if not isinstance(body, dict):
            return None
        node = body.get("fields", {}).get(segment)
        if node is None:
            return None
    return node


def _same_type_nan_free(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Inequality compares values of the same type, and never a NaN."""
    if v.type_rank(left) != v.type_rank(right):
        return False
    key = v.sort_key(left)
    return not (len(key) == 3 and key[1] == 0)


def _compare(op: str, doc: dict[str, Any], value: dict[str, Any]) -> bool:
    if op == "EQUAL":
        return v.sort_key(doc) == v.sort_key(value)
    if op == "NOT_EQUAL":
        return _same_type_nan_free(doc, value) and v.sort_key(doc) != v.sort_key(value)
    if op in ("ARRAY_CONTAINS", "ARRAY_CONTAINS_ANY", "IN", "NOT_IN"):
        return _membership(op, doc, value)
    if not _same_type_nan_free(doc, value):
        return False
    left, right = v.sort_key(doc), v.sort_key(value)
    return {
        "LESS_THAN": left < right,
        "LESS_THAN_OR_EQUAL": left <= right,
        "GREATER_THAN": left > right,
        "GREATER_THAN_OR_EQUAL": left >= right,
    }[op]


def _membership(op: str, doc: dict[str, Any], value: dict[str, Any]) -> bool:
    options = []
    if op in ("IN", "NOT_IN", "ARRAY_CONTAINS_ANY"):
        if "arrayValue" not in value:
            raise bad(f"{op} takes an array value.")
        options = [v.sort_key(item) for item in value["arrayValue"].get("values", [])]
    if op == "ARRAY_CONTAINS":
        if "arrayValue" not in doc:
            return False
        items = [v.sort_key(item) for item in doc["arrayValue"].get("values", [])]
        return v.sort_key(value) in items
    if op == "ARRAY_CONTAINS_ANY":
        if "arrayValue" not in doc:
            return False
        items = [v.sort_key(item) for item in doc["arrayValue"].get("values", [])]
        return any(item in options for item in items)
    if op == "IN":
        return v.sort_key(doc) in options
    # NOT_IN: the value is of some other type, and is not one of the options.
    return "nullValue" not in doc and v.sort_key(doc) not in options


def _unary(op: str, doc: dict[str, Any]) -> bool:
    kind = next(iter(doc))
    if op == "IS_NAN":
        return kind == "doubleValue" and v.sort_key(doc)[1] == 0
    if op == "IS_NULL":
        return kind == "nullValue"
    if op == "IS_NOT_NAN":
        # Only a number that is not NaN passes; its sort key has 1 where NaN has 0.
        return kind in ("integerValue", "doubleValue") and v.sort_key(doc)[1] == 1
    return kind != "nullValue"


def matches(tree: dict[str, Any], fields: dict[str, Any], name: str, depth: int = 0) -> bool:
    """Whether one document passes the filter tree."""
    if depth > MAX_DEPTH:
        raise bad("A filter may nest at most 20 levels deep.")
    if "compositeFilter" in tree:
        body = tree["compositeFilter"]
        subs = body.get("filters", [])
        if not subs or len(subs) > MAX_FILTERS:
            raise bad("A composite filter holds 1 to 100 filters.")
        results = (matches(sub, fields, name, depth + 1) for sub in subs)
        if body.get("op") == "AND":
            return all(results)
        if body.get("op") == "OR":
            return any(results)
        raise bad("A composite filter is AND or OR.")
    if "fieldFilter" in tree:
        body = tree["fieldFilter"]
        op = body.get("op", "")
        if op not in FIELD_OPS:
            raise bad("A field filter has a known operator.")
        doc = stored_at(fields, name, field_path(body.get("field", {}).get("fieldPath")))
        if doc is None:
            return False
        return _compare(op, doc, v.stored(body.get("value")))
    if "unaryFilter" in tree:
        body = tree["unaryFilter"]
        op = body.get("op", "")
        if op not in UNARY_OPS:
            raise bad("A unary filter is IS_NAN, IS_NULL, IS_NOT_NAN or IS_NOT_NULL.")
        doc = stored_at(fields, name, field_path(body.get("field", {}).get("fieldPath")))
        return doc is not None and _unary(op, doc)
    raise bad("A filter is a composite, a field or a unary filter.")
