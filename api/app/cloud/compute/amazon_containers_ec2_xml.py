"""EC2's query form in and XML out.

A form field such as `TagSpecification.1.Tag.2.Key=env` becomes a nested tree, where numbered
names are lists. Amazon's XML response names are written as the model has them, and its error is
the EC2 shape with `RequestID`, not `RequestId`.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qsl
from xml.sax.saxutils import escape

from app.cloud.call import Refused

NAMESPACE = "http://ec2.amazonaws.com/doc/2016-11-15/"
MAX_FIELDS = 2000
MAX_DEPTH = 8
Node = dict[str, Any]


def parse_form(body: str) -> Node:
    """`A.1.B=x` becomes {"A": {"1": {"B": "x"}}}. A name sent twice, or a name that is both a value
    and a list, is refused."""
    tree: Node = {}
    fields = parse_qsl(body, keep_blank_values=True, strict_parsing=False)
    if len(fields) > MAX_FIELDS:
        raise Refused("RequestLimitExceeded", "The request has too many fields.", 400)
    for key, value in fields:
        parts = key.split(".")
        if len(parts) > MAX_DEPTH or not all(parts):
            raise Refused(
                "InvalidParameterValue",
                "A parameter name is not in the form this service reads.",
                400,
            )
        node = tree
        for part in parts[:-1]:
            child = node.setdefault(part, {})
            if not isinstance(child, dict):
                raise Refused(
                    "InvalidParameterCombination",
                    "A parameter is sent both as a value and as a list.",
                    400,
                )
            node = child
        if parts[-1] in node:
            raise Refused("InvalidParameterCombination", "A parameter is sent twice.", 400)
        node[parts[-1]] = value
    return tree


def items(node: Node, name: str) -> list[Any]:
    """The numbered items of a list. A list sent without numbers is refused."""
    found = node.get(name)
    if found is None:
        return []
    if isinstance(found, str) or not all(key.isdigit() for key in found):
        raise Refused(
            "InvalidParameterValue", f"{name} is sent as numbered items, such as {name}.1.", 400
        )
    return [found[key] for key in sorted(found, key=int)]


def strings(node: Node, name: str) -> list[str]:
    """A numbered list of plain values, such as instance IDs. A structure sent in its place is
    refused."""
    out: list[str] = []
    for item in items(node, name):
        if not isinstance(item, str):
            raise Refused(
                "InvalidParameterValue", f"{name} takes plain values, not structures.", 400
            )
        out.append(item)
    return out


def records(node: Node, name: str) -> list[Node]:
    """A numbered list of structures, such as tags. A plain value sent in their place is refused."""
    out: list[Node] = []
    for item in items(node, name):
        if not isinstance(item, dict):
            raise Refused(
                "InvalidParameterValue", f"{name} takes structures, not plain values.", 400
            )
        out.append(item)
    return out


def text_of(node: Node, name: str) -> str | None:
    """A single value. A list or a sub-tree sent where a value belongs is refused."""
    found = node.get(name)
    if found is None:
        return None
    if not isinstance(found, str):
        raise Refused("InvalidParameterValue", f"{name} is a single value, not a list.", 400)
    return found


def flag(node: Node, name: str, default: bool = False) -> bool:
    value = text_of(node, name)
    if value is None:
        return default
    if value not in ("true", "false"):
        raise Refused("InvalidParameterValue", f"{name} must be true or false.", 400)
    return value == "true"


def number(node: Node, name: str, low: int, high: int) -> int | None:
    value = text_of(node, name)
    if value is None:
        return None
    if not value.isdigit() or not low <= int(value) <= high:
        raise Refused(
            "InvalidParameterValue", f"{name} must be a whole number from {low} to {high}.", 400
        )
    return int(value)


def element(name: str, value: Any) -> str:
    """One XML element: a dict is a sub-tree, a list is <item> children."""
    if isinstance(value, dict):
        return (
            f"<{name}>" + "".join(element(key, item) for key, item in value.items()) + f"</{name}>"
        )
    if isinstance(value, list):
        if not value:
            return f"<{name}/>"
        return f"<{name}>" + "".join(element("item", item) for item in value) + f"</{name}>"
    return f"<{name}>{escape(str(value))}</{name}>"


def answer_xml(action: str, fields: Node, request_id: str) -> str:
    """The success document: `<ActionResponse>` with the request id and the fields of the answer."""
    inner = "".join(element(key, value) for key, value in fields.items())
    return (
        f'<{action}Response xmlns="{NAMESPACE}">'
        f"<requestId>{request_id}</requestId>{inner}</{action}Response>"
    )


def error_xml(code: str, message: str, request_id: str) -> str:
    """The failure document, in EC2's own shape."""
    return (
        "<Response><Errors><Error>"
        f"<Code>{escape(code)}</Code><Message>{escape(message)}</Message>"
        f"</Error></Errors><RequestID>{request_id}</RequestID></Response>"
    )
