"""The small shared pieces of the Google network calls: refusals in Google's words, the JSON body,
the key prefix rule, page tokens, and the time and id of what a call writes."""

import base64
import json
import re
import uuid
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from app.cloud.call import Refused

NAME = re.compile(r"^[a-z]([a-z0-9-]{0,61}[a-z0-9])?$")
PROJECT = re.compile(r"^[a-z][a-z0-9:.-]{4,99}$")
MAX_PAGE = 1000
DEFAULT_PAGE = 100

# Fields of a document that would need a service this machine does not run. A call that sets one
# of them is refused, and never accepted and ignored.
REFUSED_FIELDS: dict[str, str] = {
    "cdnPolicy": "Cloud CDN needs Google's edge network.",
    "enableCDN": "Cloud CDN needs Google's edge network.",
    "securityPolicy": "Cloud Armor needs Google's edge network.",
    "edgeSecurityPolicy": "Cloud Armor needs Google's edge network.",
    "iap": "Identity-Aware Proxy needs Google's sign-in.",
    "securitySettings": "Security settings of a backend need Google's mutual TLS.",
    "serviceBindings": "Service bindings need Google's service mesh.",
    "connectionTrackingPolicy": "Connection tracking needs Google's network.",
    "sessionAffinity": "Session affinity is not run here; use NONE.",
    "failoverPolicy": "Failover between backend services is not run here.",
    "outlierDetection": "Outlier detection is not run here.",
    "circuitBreakers": "Circuit breakers are not run here.",
    "localityLbPolicies": "Locality load balancing policies are not run here.",
}


def refused_field(body: Mapping[str, Any], fields: Iterable[str] | None = None) -> None:
    """Refuses a document that sets a field this machine cannot run. A value that is empty or
    the default is not set, so `enableCDN: false` and `sessionAffinity: NONE` pass."""
    for name in fields or REFUSED_FIELDS:
        value = body.get(name)
        if name == "sessionAffinity" and value in (None, "", "NONE"):
            continue
        if value not in (None, False, "", {}, []) and name in REFUSED_FIELDS:
            raise not_built(REFUSED_FIELDS[name])


def not_built(sentence: str) -> Refused:
    """A call this machine cannot run. Google's status for it is UNIMPLEMENTED."""
    return Refused("UNIMPLEMENTED", f"This cannot run on one machine. {sentence}", 501)


def missing(kind: str, name: str) -> Refused:
    return Refused("NOT_FOUND", f"The {kind} {name} was not found.", 404)


def exists(kind: str, name: str) -> Refused:
    return Refused("ALREADY_EXISTS", f"The {kind} {name} already exists.", 409)


def invalid(message: str) -> Refused:
    return Refused("INVALID_ARGUMENT", message, 400)


def precondition(message: str) -> Refused:
    return Refused("FAILED_PRECONDITION", message, 400)


def forbidden(message: str) -> Refused:
    return Refused("PERMISSION_DENIED", message, 403)


def allowed(prefix: str | None, name: str) -> bool:
    """A key may use the names that start with its prefix. A key with no prefix may use nothing
    here, and an empty prefix means every name; this is the rule of the other network parts."""
    return prefix is not None and name.startswith(prefix)


def check_name(name: str, kind: str) -> None:
    if not NAME.match(name):
        raise invalid(f"The {kind} name must be 1 to 63 lower case letters, digits or hyphens.")


def check_prefix(prefix: str | None, name: str) -> None:
    if not allowed(prefix, name):
        raise forbidden("This key may not use that name.")


def json_body(raw: bytes, limit: int) -> dict[str, Any]:
    """The body as a JSON object. An empty body is an empty object, as Google reads it."""
    if len(raw) > limit:
        raise Refused("INVALID_ARGUMENT", "The document is too large for this machine.", 400)
    if not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise invalid("The request body is not JSON.") from None
    if not isinstance(value, dict):
        raise invalid("The request body must be a JSON object.")
    return value


def page_size(value: str | None) -> int:
    if value is None or value == "":
        return DEFAULT_PAGE
    try:
        size = int(value)
    except ValueError:
        raise invalid("pageSize must be a whole number.") from None
    if size < 1:
        raise invalid("pageSize must be at least 1.")
    return min(size, MAX_PAGE)


def page_token_out(name: str) -> str:
    """The token of the page after `name`. Rows are read in name order, so it is a key, not an
    offset, and two pages cannot repeat or skip a row."""
    raw = json.dumps({"after": name}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def page_token_in(token: str | None) -> str | None:
    if not token:
        return None
    try:
        padded = token + "=" * (-len(token) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded.encode()))
        after = value["after"]
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise invalid("The page token is not valid.") from None
    if not isinstance(after, str):
        raise invalid("The page token is not valid.")
    return after


def stamp(now: datetime) -> str:
    """RFC 3339 with a `Z`, as Google writes its times, to the second."""
    return now.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def new_id() -> str:
    return str(uuid.uuid4().int % 10**19)
