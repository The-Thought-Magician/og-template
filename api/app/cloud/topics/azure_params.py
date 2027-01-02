"""Query values, names and the bare responses of Queue Storage, shared by its calls."""

import re
from datetime import UTC, datetime
from email.utils import format_datetime
from xml.sax.saxutils import escape

from starlette.responses import Response

from app.cloud.call import Call, Refused

VERSION: str = "x-ms-version"
DECLARATION = '<?xml version="1.0" encoding="utf-8"?>'
# Lower-case letters, digits and single dashes between them. The length is checked apart.
QUEUE_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
# A metadata name is a C# identifier, as Azure's naming rule has it.
META_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
META_PREFIX = "x-ms-meta-"
# Not confirmed: Azure's metadata size limit is not in the facts file, so 8 KB is our own bound.
METADATA_LIMIT = 8 * 1024
# The largest integer a query value takes here, as a signed 32-bit number.
INT_MAX = 2**31 - 1


def number(query: dict[str, str], key: str, low: int, high: int, default: int) -> int:
    """An integer query value in [low, high], or `default` when the query leaves it out."""
    text = query.get(key)
    if text is None:
        return default
    return _parsed(text, key, low, high)


def needed_number(query: dict[str, str], key: str, low: int, high: int) -> int:
    """An integer query value that the operation requires."""
    text = query.get(key)
    if text is None:
        raise Refused("MissingRequiredQueryParameter", f"The {key} parameter is required.", 400)
    return _parsed(text, key, low, high)


def _parsed(text: str, key: str, low: int, high: int) -> int:
    try:
        value = int(text)
    except ValueError:
        raise Refused(
            "InvalidQueryParameterValue", f"The {key} parameter is not a number.", 400
        ) from None
    if not low <= value <= high:
        raise Refused("OutOfRangeQueryParameterValue", f"The {key} parameter is out of range.", 400)
    return value


def check_name(name: str) -> str:
    """A queue name of 3 to 63 characters in the allowed form. Azure answers OutOfRangeInput."""
    if not 3 <= len(name) <= 63 or not QUEUE_NAME.fullmatch(name):
        raise Refused("OutOfRangeInput", "One of the request inputs is out of range.", 400)
    return name


def may(caller_prefix: str | None, name: str) -> None:
    """Refuses a queue name the key may not use. A key with no prefix may use no queue."""
    if caller_prefix is None or not name.startswith(caller_prefix):
        raise Refused("AuthorizationPermissionMismatch", "This key may not use that queue.", 403)


def rfc1123(when: datetime) -> str:
    return format_datetime(when.astimezone(UTC), usegmt=True)


def _headers(call: Call) -> dict[str, str]:
    # The version header is required, and checked before any call gets here.
    return {"x-ms-request-id": call.request.request_id, VERSION: call.request.headers[VERSION]}


def empty(call: Call, status: int, extra: dict[str, str] | None = None) -> Response:
    return Response(b"", status, headers=_headers(call) | (extra or {}))


def xml_response(call: Call, status: int, body: str) -> Response:
    return Response(body, status, headers=_headers(call), media_type="application/xml")


def attribute(value: str) -> str:
    """Escapes a value for a double-quoted XML attribute."""
    return escape(value, {'"': "&quot;"})
