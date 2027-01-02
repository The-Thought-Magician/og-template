"""The Atom XML of the administration client: entries, feeds, errors, and the rules inside them.

Input is parsed with DTDs and entities refused, so a body cannot expand itself or read a file.
The names of the elements and namespaces are the ones the client reads (facts file, section 5.3).
The error root name `Error` is not confirmed against Azure.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from app.cloud.bus.rules import CORRELATION_FIELDS

__all__ = [
    "ATOM",
    "DESCRIPTIONS",
    "FOREVER",
    "SB",
    "XSI",
    "XmlError",
    "child",
    "local_name",
    "description_xml",
    "duration_seconds",
    "duration_text",
    "entry_xml",
    "error_xml",
    "feed_xml",
    "find_description",
    "parse",
    "rule_from_xml",
    "rule_xml",
    "text_of",
]

ATOM = "http://www.w3.org/2005/Atom"
SB = "http://schemas.microsoft.com/netservices/2010/10/servicebus/connect"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
MAX_BYTES = 1 << 20
DESCRIPTIONS = (
    "QueueDescription",
    "TopicDescription",
    "SubscriptionDescription",
    "RuleDescription",
)
FOREVER = "P10675199DT2H48M5.4775807S"
# The seconds in FOREVER, rounded down. A duration this long means no limit.
FOREVER_SECONDS = 922337203685
_DURATION = re.compile(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?")
# A DTD, or an entity, starts with <! and is not a comment or a CDATA section.
_DECLARATION = re.compile(rb"<!(?!--|\[CDATA\[)")
_FILTER_TYPES = {"SqlFilter", "CorrelationFilter", "TrueFilter", "FalseFilter"}


class XmlError(ValueError):
    """A body that is not the XML the client sends. The text goes back as the error detail."""


def parse(body: bytes) -> ET.Element:
    """Reads a body. A body that has a DTD or an entity, or is too big, raises XmlError."""
    if len(body) > MAX_BYTES:
        raise XmlError("The body is too big.")
    # The client sends UTF-8. A NUL byte means another encoding, such as UTF-16, where the DTD
    # check below would not see "<!", so such a body is refused here.
    if b"\x00" in body:
        raise XmlError("The body must be UTF-8 XML.")
    if _DECLARATION.search(body):
        raise XmlError("A DTD or an entity is not allowed.")
    try:
        # Safe here: the DTD check above refuses entities, and expat does not read files.
        return ET.fromstring(body)
    except ET.ParseError as error:
        raise XmlError("The body is not XML.") from error


def local_name(element: ET.Element) -> str:
    """The tag of an element without its namespace."""
    return element.tag.rpartition("}")[2]


def child(element: ET.Element, name: str) -> ET.Element | None:
    """The first child with this local name, in any namespace."""
    for item in element:
        if local_name(item) == name:
            return item
    return None


def text_of(element: ET.Element, name: str) -> str | None:
    found = child(element, name)
    if found is None:
        return None
    return (found.text or "").strip()


def find_description(root: ET.Element, names: tuple[str, ...]) -> ET.Element | None:
    """The first element in the body whose local name is one of `names`."""
    for element in root.iter():
        if local_name(element) in names:
            return element
    return None


def duration_seconds(text: str) -> float:
    """Reads an ISO 8601 duration such as PT1M or P10D, with days, hours, minutes and seconds."""
    stripped = text.strip()
    match = _DURATION.fullmatch(stripped)
    # A bare P, or a T with no time after it, has no length: "PT" and "P1DT" are refused.
    if match is None or stripped == "P" or stripped.endswith("T"):
        raise XmlError(f"{text} is not a duration.")
    days, hours, minutes, seconds = (float(part) if part else 0.0 for part in match.groups())
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def duration_text(seconds: float | None) -> str:
    """Writes seconds as an ISO 8601 duration. None, or a length that is forever, is FOREVER."""
    if seconds is None or seconds >= FOREVER_SECONDS:
        return FOREVER
    whole = int(seconds)
    fraction = seconds - whole
    days, rest = divmod(whole, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    date = f"{days}D" if days else ""
    clock = ""
    if hours:
        clock += f"{hours}H"
    if minutes:
        clock += f"{minutes}M"
    if secs or fraction:
        clock += ("%.7f" % (secs + fraction)).rstrip("0").rstrip(".") + "S"
    text = "P" + date + ("T" + clock if clock else "")
    return "PT0S" if text == "P" else text


def description_xml(kind: str, values: dict[str, str], extra: str = "") -> str:
    """A description element with one child per value.
    `extra` is XML already written, such as counts."""
    children = "".join(f"<{name}>{escape(value)}</{name}>" for name, value in values.items())
    return f'<{kind} xmlns="{SB}" xmlns:i="{XSI}">{children}{extra}</{kind}>'


def entry_xml(title: str, path: str, content: str, stamp: str) -> str:
    """One Atom entry: its title and link, and the content that holds the description."""
    return (
        f'<entry xmlns="{ATOM}"><id>{escape(path)}</id><title type="text">{escape(title)}</title>'
        f"<published>{stamp}</published><updated>{stamp}</updated>"
        f'<link rel="self" href={quoteattr(path)}/>'
        f'<content type="application/xml">{content}</content></entry>'
    )


def feed_xml(path: str, entries: list[str], stamp: str) -> str:
    return (
        f'<feed xmlns="{ATOM}"><id>{escape(path)}</id><title type="text">{escape(path)}</title>'
        f"<updated>{stamp}</updated>{''.join(entries)}</feed>"
    )


def error_xml(code: int, detail: str) -> str:
    return f"<Error><Code>{code}</Code><Detail>{escape(detail)}</Detail></Error>"


def rule_from_xml(element: ET.Element) -> dict[str, Any]:
    """The rule a RuleDescription holds, as the rules part checks it."""
    flt = child(element, "Filter")
    if flt is None:
        raise XmlError("The rule has no filter.")
    kind = _type_of(flt)
    if kind == "SqlFilter":
        stored: dict[str, Any] = {"type": "sql", "expression": text_of(flt, "SqlExpression") or ""}
    elif kind == "CorrelationFilter":
        stored = {
            "type": "correlation",
            "fields": _correlation_fields(flt),
            "properties": _correlation_properties(flt),
        }
    elif kind == "TrueFilter":
        stored = {"type": "true"}
    elif kind == "FalseFilter":
        stored = {"type": "false"}
    else:
        raise XmlError("The filter type is not known.")
    action = child(element, "Action")
    stored_action = None
    if action is not None and _type_of(action) == "SqlRuleAction":
        stored_action = {"type": "sql", "expression": text_of(action, "SqlExpression") or ""}
    return {"filter": stored, "action": stored_action}


def _type_of(element: ET.Element) -> str:
    """The local name of the xsi:type of an element, such as SqlFilter from d6p1:SqlFilter."""
    return element.get(f"{{{XSI}}}type", "").rpartition(":")[2]


def _correlation_fields(flt: ET.Element) -> dict[str, str]:
    fields: dict[str, str] = {}
    for name in CORRELATION_FIELDS:
        value = text_of(flt, name)
        if value is not None:
            fields[name] = value
    return fields


def _correlation_properties(flt: ET.Element) -> dict[str, str]:
    properties: dict[str, str] = {}
    bag = child(flt, "Properties")
    if bag is None:
        return properties
    for pair in bag:
        key = text_of(pair, "Key")
        if key is not None:
            properties[key] = text_of(pair, "Value") or ""
    return properties


def rule_xml(stored: dict[str, Any], stamp: str) -> str:
    """The description of a stored rule, as the client reads it."""
    flt = stored["filter"]
    kind = flt["type"]
    if kind == "sql":
        text = escape(flt["expression"])
        body = f'<Filter i:type="SqlFilter"><SqlExpression>{text}</SqlExpression></Filter>'
    elif kind == "correlation":
        body = '<Filter i:type="CorrelationFilter">' + _fields_xml(flt) + "</Filter>"
    else:
        body = f'<Filter i:type="{"TrueFilter" if kind == "true" else "FalseFilter"}"/>'
    action = stored.get("action")
    if action:
        text = escape(action["expression"])
        body += f'<Action i:type="SqlRuleAction"><SqlExpression>{text}</SqlExpression></Action>'
    else:
        body += '<Action i:type="EmptyRuleAction"/>'
    return f'<RuleDescription xmlns="{SB}" xmlns:i="{XSI}">{body}</RuleDescription>'


def _fields_xml(flt: dict[str, Any]) -> str:
    parts = [f"<{name}>{escape(value)}</{name}>" for name, value in flt.get("fields", {}).items()]
    pairs = "".join(
        f"<KeyValueOfstringanyType><Key>{escape(name)}</Key>"
        f"<Value>{escape(str(value))}</Value></KeyValueOfstringanyType>"
        for name, value in flt.get("properties", {}).items()
    )
    return "".join(parts) + f"<Properties>{pairs}</Properties>"
