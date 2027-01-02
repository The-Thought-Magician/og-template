"""The XML of Route 53: its namespace, the reading of a request body, the writing of an answer,
and the shape of its errors. Route 53 is REST-XML: the operation is in the path and the method,
the parameters are in the path, the query and the body, and the answer is an XML document."""

import re
from typing import Any
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from starlette.responses import Response

from app.cloud.call import Refused

NAMESPACE = "https://route53.amazonaws.com/doc/2013-04-01/"
SERVICE = "route53"
INTERNAL = Refused("InternalFailure", "The server failed. Try again.", 500)
ID = re.compile(r"[A-Za-z0-9]{1,32}")


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def read(body: bytes) -> Any:
    """The body as nested dicts keyed by element name. A repeated element is a list. A body
    with a document type is refused, as entities are not read."""
    if not body.strip():
        return {}
    if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
        raise Refused("InvalidInput", "The XML holds a document type, which is not read here.", 400)
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        raise Refused("InvalidInput", "The request body is not well-formed XML.", 400) from None
    return {local(root.tag): _node(root)}


def _node(element: ElementTree.Element) -> Any:
    if len(element) == 0:
        return (element.text or "").strip()
    found: dict[str, Any] = {}
    for child in element:
        key = local(child.tag)
        value = _node(child)
        if key in found:
            found[key] = (
                [*found[key], value] if isinstance(found[key], list) else [found[key], value]
            )
        else:
            found[key] = value
    return found


def items(node: Any, key: str) -> list[Any]:
    """Every child of a node with one name, as a list, whether one was sent or many."""
    if not isinstance(node, dict) or key not in node:
        return []
    value = node[key]
    return value if isinstance(value, list) else [value]


def text(node: Any, key: str, default: str | None = None) -> str | None:
    if not isinstance(node, dict) or key not in node:
        return default
    value = node[key]
    return value if isinstance(value, str) else default


def _el(name: str, value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "".join(_el(name, item) for item in value)
    if isinstance(value, dict):
        return f"<{name}>{''.join(_el(k, v) for k, v in value.items())}</{name}>"
    if isinstance(value, bool):
        value = "true" if value else "false"
    return f"<{name}>{escape(str(value))}</{name}>"


def element(name: str, body: dict[str, Any]) -> str:
    """An answer document: the operation's element, named as Route 53 names it."""
    inner = "".join(_el(key, value) for key, value in body.items())
    return f'<?xml version="1.0"?><{name} xmlns="{NAMESPACE}">{inner}</{name}>'


def reply(
    name: str, body: dict[str, Any], status: int = 200, location: str | None = None
) -> Response:
    headers = {"location": location} if location else None
    return Response(element(name, body), status, headers=headers, media_type="text/xml")


def render(refused: Refused, request_id: str) -> Response:
    fault = "Receiver" if refused.status >= 500 else "Sender"
    body = (
        f'<?xml version="1.0"?><ErrorResponse xmlns="{NAMESPACE}">'
        f"<Error><Type>{fault}</Type><Code>{escape(refused.code)}</Code>"
        f"<Message>{escape(refused.message)}</Message></Error>"
        f"<RequestId>{request_id}</RequestId></ErrorResponse>"
    )
    return Response(body, refused.status, media_type="text/xml")
