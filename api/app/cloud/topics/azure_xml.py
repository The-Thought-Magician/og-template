"""The XML bodies of Queue Storage. A body is read with DOCTYPE and entities refused and a depth
limit, so it cannot make the parser expand or nest without bound. Text that goes out is escaped."""

import xml.etree.ElementTree as ET

from app.cloud.call import Refused

MAX_DEPTH = 16
NOT_XML = "The request body is not the XML this operation takes."


def parse(raw: bytes, root: str) -> ET.Element | None:
    """The document's root element, which must be named `root`. An empty body gives None."""
    if not raw.strip():
        return None
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise Refused("InvalidXmlDocument", "A DOCTYPE or an entity is not accepted.", 400)
    try:
        node = ET.fromstring(raw)
    except ET.ParseError:
        raise Refused("InvalidXmlDocument", NOT_XML, 400) from None
    if node.tag != root:
        raise Refused("InvalidXmlDocument", NOT_XML, 400)
    if _depth(node) > MAX_DEPTH:
        raise Refused("InvalidXmlDocument", "The XML is nested too deeply.", 400)
    return node


def _depth(root: ET.Element) -> int:
    """The deepest level, counted without recursion so a deep body cannot exhaust the stack."""
    deepest = 0
    stack = [(root, 1)]
    while stack:
        node, depth = stack.pop()
        deepest = max(deepest, depth)
        stack.extend((child, depth + 1) for child in node)
    return deepest


def required(node: ET.Element, name: str) -> ET.Element:
    found = node.find(name)
    if found is None:
        raise Refused("MissingRequiredXmlNode", f"The {name} element is required.", 400)
    return found


def value_of(node: ET.Element) -> str:
    return node.text or ""
