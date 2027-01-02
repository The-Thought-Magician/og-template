"""SNS's form calls. The flat parameters `Name.member.N` (lists) and `Name.entry.N` (maps) become
Python values, and each answer is written as SNS's XML.

A list is a Python list, a map is a dict, and a member or entry of a list is a dict or a text.
"""

import re
from typing import Any
from urllib.parse import parse_qsl
from xml.sax.saxutils import escape

from app.cloud.call import Refused

NAMESPACE = "http://sns.amazonaws.com/doc/2010-03-31/"
MAX_FIELDS = 1000
INDEX = re.compile(r"[1-9][0-9]*")


def _invalid(message: str) -> Refused:
    return Refused("InvalidParameter", message, 400)


def decode(text: str) -> tuple[str, dict[str, Any]]:
    """The action and its parameters, without Action and Version. `text` is a form, as sent or
    as a query string."""
    try:
        pairs = parse_qsl(text, keep_blank_values=True, max_num_fields=MAX_FIELDS)
    except ValueError:
        raise _invalid("The request has too many parameters.") from None
    tree: dict[str, Any] = {}
    for key, value in pairs:
        if "\x00" in key or "\x00" in value:
            raise _invalid("A parameter holds a NUL character.")
        node = tree
        *path, last = key.split(".")
        for part in path:
            node = node.setdefault(part, {})
            if not isinstance(node, dict):
                raise _invalid(f"The parameter {key} cannot be read.")
        if last in node:
            raise _invalid(f"The parameter {key} is repeated.")
        node[last] = value
    action = tree.pop("Action", None)
    tree.pop("Version", None)
    if not isinstance(action, str):
        raise Refused("InvalidAction", "The request has no Action.", 400)
    return action, {key: value_of(node) for key, node in tree.items()}


def _numbered(node: Any) -> list[Any]:
    if not isinstance(node, dict) or not all(INDEX.fullmatch(key) for key in node):
        raise _invalid("A list or map parameter is numbered from 1.")
    return [node[key] for key in sorted(node, key=int)]


def _pair(entry: Any) -> tuple[str, Any]:
    """A map entry, written as key and value, or as Name and Value for message attributes."""
    if isinstance(entry, dict):
        if set(entry) == {"key", "value"} and isinstance(entry["key"], str):
            if isinstance(entry["value"], str):
                return entry["key"], entry["value"]
        if set(entry) == {"Name", "Value"} and isinstance(entry["Name"], str):
            if isinstance(entry["Value"], dict):
                return entry["Name"], value_of(entry["Value"])
    raise _invalid("A map entry needs a key and a value.")


def value_of(node: Any) -> Any:
    if isinstance(node, str):
        return node
    keys = set(node)
    if keys == {"member"}:
        return [value_of(item) for item in _numbered(node["member"])]
    if keys == {"entry"}:
        found: dict[str, Any] = {}
        for entry in _numbered(node["entry"]):
            key, value = _pair(entry)
            if key in found:
                raise _invalid("A map has a key twice.")
            found[key] = value
        return found
    return {key: value_of(item) for key, item in node.items()}


def _text(value: object) -> str:
    return escape(str(value))


def _element(name: str, value: Any) -> str:
    if value is None:
        return ""
    if name == "Attributes" and isinstance(value, dict):
        inner = "".join(
            f"<entry><key>{_text(key)}</key><value>{_text(item)}</value></entry>"
            for key, item in value.items()
        )
    elif isinstance(value, list):
        inner = "".join(f"<member>{_member(item)}</member>" for item in value)
    elif isinstance(value, dict):
        inner = "".join(_element(key, item) for key, item in value.items())
    elif isinstance(value, bool):
        inner = "true" if value else "false"
    else:
        inner = _text(value)
    return f"<{name}>{inner}</{name}>"


def _member(item: Any) -> str:
    if isinstance(item, dict):
        return "".join(_element(key, value) for key, value in item.items())
    return _text(item)


def answer(action: str, result: dict[str, Any] | None, request_id: str) -> str:
    """The XML of a successful call. An operation with no result gives only its metadata."""
    body = ""
    if result is not None:
        inner = "".join(_element(key, value) for key, value in result.items())
        body = f"<{action}Result>{inner}</{action}Result>"
    metadata = f"<ResponseMetadata><RequestId>{request_id}</RequestId></ResponseMetadata>"
    return (
        f'<?xml version="1.0"?><{action}Response xmlns="{NAMESPACE}">'
        f"{body}{metadata}</{action}Response>"
    )
