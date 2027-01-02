"""The values of DNS record sets, in Azure's own property names (ARecords, MXRecords and so on).

Each record type has its own check, so a record our DNS server could not answer is refused here,
with a plain sentence, and never stored. A record set holds one type, and a property that is not
the type's own is refused rather than kept.
"""

import ipaddress
import re
from collections.abc import Mapping
from typing import Any

from app.cloud.call import Refused
from app.cloud.network.settings_azure import azure_network_settings

TYPES = ("A", "AAAA", "CAA", "CNAME", "MX", "NS", "PTR", "SOA", "SRV", "TXT")
PROPERTY = {
    "A": "ARecords",
    "AAAA": "AAAARecords",
    "CAA": "caaRecords",
    "CNAME": "CNAMERecord",
    "MX": "MXRecords",
    "NS": "NSRecords",
    "PTR": "PTRRecords",
    "SOA": "SOARecord",
    "SRV": "SRVRecords",
    "TXT": "TXTRecords",
}
# A record set that has only one of these values is not a list in Azure's shape.
SINGLE = frozenset({"CNAME", "SOA"})
TTL_LOW, TTL_HIGH = 1, 2147483647
DEFAULT_TTL = 3600
CAA_TAGS = frozenset({"issue", "issuewild", "iodef"})
METADATA_LIMIT = 50
LABEL = re.compile(r"[a-z0-9_*](?:[a-z0-9_*-]{0,61}[a-z0-9_*])?")
INVALID_NAME = "A record set name is up to 253 characters of labels of up to 63 each."
BAD_VALUE = "A {kind} record has a value this server cannot answer."
# Each type's own fields, and the ones Azure sets and never takes from a request.
FIELDS: dict[str, frozenset[str]] = {
    "A": frozenset({"ipv4Address"}),
    "AAAA": frozenset({"ipv6Address"}),
    "CAA": frozenset({"flags", "tag", "value"}),
    "CNAME": frozenset({"cname"}),
    "MX": frozenset({"preference", "exchange"}),
    "NS": frozenset({"nsdname"}),
    "PTR": frozenset({"ptrdname"}),
    "SOA": frozenset(
        {"host", "email", "serialNumber", "refreshTime", "retryTime", "expireTime", "minimumTTL"}
    ),
    "SRV": frozenset({"priority", "weight", "port", "target"}),
    "TXT": frozenset({"value"}),
}
READ_ONLY = frozenset({"id", "name", "type", "fqdn", "provisioningState"})


def relative_name(text: str) -> str:
    """A name inside the zone, in lower case. The apex is "@", as Azure writes it."""
    name = text.strip().lower().rstrip(".")
    if name in ("", "@"):
        return "@"
    if len(name) > 253 or not all(LABEL.fullmatch(label) for label in name.split(".")):
        raise Refused("InvalidResourceName", INVALID_NAME, 400)
    return name


def host_name(text: object, kind: str) -> str:
    """A name a record points at. It may end with a dot, and it is kept as it was written."""
    name = str(text).strip().lower().rstrip(".")
    if not name or len(name) > 253 or not all(LABEL.fullmatch(part) for part in name.split(".")):
        raise Refused("InvalidRequestContent", BAD_VALUE.format(kind=kind), 400)
    return str(text).strip().lower()


def ttl_of(props: Mapping[str, Any]) -> int:
    """The time to live of a record set, in seconds. Azure's default is used when none is sent."""
    value = props.get("TTL", DEFAULT_TTL)
    if isinstance(value, bool) or not isinstance(value, int) or not TTL_LOW <= value <= TTL_HIGH:
        raise Refused("InvalidRequestContent", "TTL is a whole number of seconds from 1 up.", 400)
    return value


def metadata_of(props: Mapping[str, Any]) -> dict[str, str]:
    """The metadata of a record set: text keys and text values, a limited number of them."""
    value = props.get("metadata") or {}
    if not isinstance(value, dict) or len(value) > METADATA_LIMIT:
        raise Refused("InvalidRequestContent", "metadata is up to 50 text pairs.", 400)
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        raise Refused("InvalidRequestContent", "metadata is up to 50 text pairs.", 400)
    return {str(k): str(v) for k, v in value.items()}


def check_only_type(record_type: str, props: Mapping[str, Any]) -> None:
    """Refuses the properties a record set of this type cannot hold. Read-only ones are dropped."""
    allowed = {"TTL", "metadata", PROPERTY[record_type]} | READ_ONLY
    extra = sorted(set(props) - allowed)
    if extra:
        raise Refused("NotSupported", f"{', '.join(extra)} is not run on this server.", 400)


def _count(items: Any, kind: str) -> list[Any]:
    limit = azure_network_settings().network_azure_record_value_limit
    if not isinstance(items, list) or not items or len(items) > limit:
        message = f"A {kind} record set holds 1 to {limit} values."
        raise Refused("InvalidRequestContent", message, 400)
    return items


def _fields(item: object, kind: str, names: frozenset[str]) -> dict[str, Any]:
    if not isinstance(item, dict) or set(item) - names:
        raise Refused("InvalidRequestContent", BAD_VALUE.format(kind=kind), 400)
    return item


def _int(value: object, low: int, high: int, kind: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Refused("InvalidRequestContent", BAD_VALUE.format(kind=kind), 400)
    return value


def _address(text: object, version: int, kind: str) -> str:
    try:
        address = ipaddress.ip_address(str(text))
    except ValueError:
        raise Refused("InvalidRequestContent", BAD_VALUE.format(kind=kind), 400) from None
    if address.version != version:
        raise Refused("InvalidRequestContent", BAD_VALUE.format(kind=kind), 400)
    return str(address)


def _texts(value: object) -> list[str]:
    """The strings of a TXT value. A quote or a backslash is refused: the DNS server writes the
    strings between quotes and does not escape them."""
    if not isinstance(value, list) or not value:
        raise Refused("InvalidRequestContent", BAD_VALUE.format(kind="TXT"), 400)
    for text in value:
        if not isinstance(text, str) or not 1 <= len(text) <= 255 or _unsafe(text):
            raise Refused("InvalidRequestContent", BAD_VALUE.format(kind="TXT"), 400)
    return list(value)


def _unsafe(text: str) -> bool:
    return '"' in text or "\\" in text


def _one(record_type: str, item: Mapping[str, Any]) -> dict[str, Any]:
    """One value of a type, checked and written in Azure's field names."""
    kind = record_type
    if record_type == "A":
        return {"ipv4Address": _address(item.get("ipv4Address"), 4, kind)}
    if record_type == "AAAA":
        return {"ipv6Address": _address(item.get("ipv6Address"), 6, kind)}
    if record_type == "CNAME":
        return {"cname": host_name(item.get("cname", ""), kind)}
    if record_type == "MX":
        pref = _int(item.get("preference"), 0, 65535, kind)
        return {"preference": pref, "exchange": host_name(item.get("exchange", ""), kind)}
    if record_type == "NS":
        return {"nsdname": host_name(item.get("nsdname", ""), kind)}
    if record_type == "PTR":
        return {"ptrdname": host_name(item.get("ptrdname", ""), kind)}
    if record_type == "SRV":
        priority = _int(item.get("priority"), 0, 65535, kind)
        weight = _int(item.get("weight"), 0, 65535, kind)
        port = _int(item.get("port"), 0, 65535, kind)
        target = host_name(item.get("target", ""), kind)
        return {"priority": priority, "weight": weight, "port": port, "target": target}
    if record_type == "CAA":
        flags = _int(item.get("flags", 0), 0, 255, kind)
        tag, value = item.get("tag"), item.get("value")
        # The tag is checked for its type first: a list or a dict is not hashable, so `in` would
        # fail.
        if not isinstance(tag, str) or tag not in CAA_TAGS:
            raise Refused("InvalidRequestContent", BAD_VALUE.format(kind=kind), 400)
        if not isinstance(value, str) or len(value) > 255 or _unsafe(value):
            raise Refused("InvalidRequestContent", BAD_VALUE.format(kind=kind), 400)
        return {"flags": flags, "tag": tag, "value": value}
    # SOA is the only type left: values_of answers TXT itself.
    return _soa(item)


def _soa(item: Mapping[str, Any]) -> dict[str, Any]:
    """The start of authority. Its numbers are whole and not negative; the names are checked."""
    out: dict[str, Any] = {
        "host": host_name(item.get("host", ""), "SOA"),
        "email": host_name(item.get("email", ""), "SOA"),
    }
    out["serialNumber"] = _int(item.get("serialNumber"), 0, 2**32 - 1, "SOA")
    for key in ("refreshTime", "retryTime", "expireTime", "minimumTTL"):
        out[key] = _int(item.get(key), 0, 2**31 - 1, "SOA")
    return out


def values_of(record_type: str, props: Mapping[str, Any]) -> dict[str, Any]:
    """The value property of a record set of this type, checked. Raises Refused on a bad one."""
    if record_type not in TYPES:
        raise Refused("InvalidRequestContent", "The record type is not one Azure has.", 400)
    key = PROPERTY[record_type]
    given = props.get(key)
    if record_type == "TXT":
        items = [_fields(each, "TXT", frozenset({"value"})) for each in _records(given)]
        return {key: [{"value": _texts(each.get("value"))} for each in items]}
    if record_type in SINGLE:
        if given is None:
            raise Refused("InvalidRequestContent", BAD_VALUE.format(kind=record_type), 400)
        return {key: _one(record_type, _fields(given, record_type, FIELDS[record_type]))}
    items = _records(given)
    names = FIELDS[record_type]
    return {key: [_one(record_type, _fields(each, record_type, names)) for each in items]}


def _records(given: object) -> list[Any]:
    """The list of values a record set sends, counted against the limit."""
    return _count(given, "record")
