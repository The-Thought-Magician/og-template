"""The values of Pub/Sub and Cloud Tasks: names, durations, times, base64 and the refusals.

Durations are strings such as "600s" and "0.100s" on the wire, and seconds in the database.
Times are RFC 3339 strings in UTC. Bytes are base64 in JSON. Refusals are raised as `Refused`
with the gRPC status name as the code and the HTTP status, as Google's error body has them.
"""

import base64
import binascii
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote

from app.cloud.call import Refused

PROJECT = re.compile(r"[A-Za-z0-9:._-]{1,255}")
TOPIC_ID = re.compile(r"[A-Za-z][A-Za-z0-9._~+%-]{2,254}")
SUB_ID = TOPIC_ID
QUEUE_ID = re.compile(r"[A-Za-z0-9-]{1,100}")
TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,500}")
LOCATION = re.compile(r"[a-z0-9-]{1,63}")
DURATION = re.compile(r"(\d{1,12})(\.\d{1,9})?s")
ATTRIBUTES_MAX = 100
KEY_MAX = 256
VALUE_MAX = 1024
ORDER_KEY_MAX = 1024
DATA_MAX = 10 * 1024 * 1024
PUBLISH_MAX = 1000
WEEK = timedelta(days=7)
DAY = timedelta(days=1)
MONTH = timedelta(days=31)


def bad(message: str) -> Refused:
    return Refused("INVALID_ARGUMENT", message, 400)


def missing(message: str) -> Refused:
    return Refused("NOT_FOUND", message, 404)


def exists(message: str) -> Refused:
    return Refused("ALREADY_EXISTS", message, 409)


def precondition(message: str) -> Refused:
    return Refused("FAILED_PRECONDITION", message, 400)


def later(message: str) -> Refused:
    """A feature this server does not have. The sentence says what to do instead."""
    return Refused("UNIMPLEMENTED", message, 501)


def parse(body: bytes) -> dict[str, Any]:
    """The body as a JSON object. An empty body is an empty object, as Google's calls with none."""
    try:
        data: object = json.loads(body or b"{}")
    except (ValueError, RecursionError):
        raise bad("The request body is not valid JSON.") from None
    if not isinstance(data, dict):
        raise bad("The request body is not a JSON object.")
    return data


def name_of(pattern: re.Pattern[str], value: str, what: str) -> str:
    if pattern.fullmatch(value) is None:
        raise bad(f"{what} is not a valid name.")
    return value


def text_of(value: Any, what: str, limit: int | None = None) -> str:
    if not isinstance(value, str):
        raise bad(f"{what} must be a string.")
    if limit is not None and len(value) > limit:
        raise bad(f"{what} is too long.")
    if "\x00" in value:
        raise bad(f"{what} holds a character that cannot be stored.")
    return value


def whole(value: Any, what: str, low: int, high: int, default: int) -> int:
    """An int32-style number. 0 or a missing value takes the default, as Google's calls do."""
    if value is None or value == 0:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise bad(f"{what} must be a whole number from {low} to {high}.")
    return value


def seconds_of(value: Any, what: str, low: timedelta, high: timedelta) -> float | None:
    """A duration string as seconds, or None when it is missing. Out of range is refused."""
    if value is None:
        return None
    found = DURATION.fullmatch(value) if isinstance(value, str) else None
    if found is None:
        raise bad(f"{what} must be a duration such as 600s.")
    seconds = float(value[:-1])
    if not low.total_seconds() <= seconds <= high.total_seconds():
        raise bad(f"{what} is out of its range.")
    return seconds


def duration_text(seconds: float) -> str:
    """Seconds as Google writes a duration: 604800 becomes 604800s, 0.1 becomes 0.1s."""
    return f"{seconds:.9f}".rstrip("0").rstrip(".") + "s"


def stamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def instant(value: Any, what: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise bad(f"{what} must be a time.")
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise bad(f"{what} must be a time.") from None
    if found.tzinfo is None:
        raise bad(f"{what} must have a time zone.")
    return found.astimezone(UTC)


def encode(data: bytes) -> str:
    return base64.b64encode(data).decode()


def decode(text: Any) -> bytes:
    """Strict base64. A character outside the alphabet is refused, not skipped."""
    if not isinstance(text, str):
        raise bad("Bytes must be base64 text.")
    try:
        return base64.b64decode(text, validate=True)
    except binascii.Error:
        raise bad("Bytes must be base64 text.") from None


def attributes_of(value: Any) -> dict[str, str]:
    """Message attributes: at most 100 pairs, keys up to 256 bytes, values up to 1024 bytes."""
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > ATTRIBUTES_MAX:
        raise bad("Attributes must be an object of at most 100 pairs.")
    out: dict[str, str] = {}
    for key, item in value.items():
        text_of(key, "An attribute key")
        text_of(item, "An attribute value")
        if not key or len(key.encode()) > KEY_MAX or len(item.encode()) > VALUE_MAX:
            raise bad("An attribute key or value is too long or empty.")
        out[key] = item
    return out


def labels_of(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise bad("Labels must be an object.")
    return {text_of(k, "A label key"): text_of(v, "A label value") for k, v in value.items()}


def mask_of(value: Any) -> set[str]:
    """The fields an update names, as sent: a comma-separated list, and it must not be empty."""
    if not isinstance(value, str) or not value.strip():
        raise bad("updateMask must name the fields to change.")
    return {part.strip() for part in value.split(",") if part.strip()}


def refuse_fields(body: dict[str, Any], why: dict[str, str]) -> None:
    """Refuses a field that is set, with the sentence for it. Absent or empty fields pass."""
    for field, sentence in why.items():
        if body.get(field) not in (None, "", {}, [], False):
            raise later(sentence)


def query_of(raw: str) -> dict[str, str]:
    """The first value of each query parameter. `$alt` and the other extras are left in the dict,
    where the handlers do not read them."""
    out: dict[str, str] = {}
    for part in raw.split("&"):
        key, _, value = part.partition("=")
        if key:
            out.setdefault(unquote(key), unquote(value.replace("+", " ")))
    return out


def page_of(query: dict[str, str]) -> tuple[int, str]:
    """The page size (100 when not sent, at most 1000) and the token, which is the last name of
    the page before. A token is a name, so it is checked like one."""
    size_text = query.get("pageSize", "")
    if size_text == "":
        size = 100
    elif size_text.isdigit() and 1 <= int(size_text) <= 1000:
        size = int(size_text)
    else:
        raise bad("pageSize must be from 1 to 1000.")
    return size, text_of(query.get("pageToken", ""), "pageToken")


def window(
    rows: list[Any], token: str, size: int, key: Callable[[Any], str]
) -> tuple[list[Any], str]:
    """The rows after the token, in name order, and the token for the next page ("" when none)."""
    after = sorted((row for row in rows if key(row) > token), key=key)
    if len(after) <= size:
        return after, ""
    return after[:size], key(after[size - 1])


HTTP_METHOD_NUMBERS = ("POST", "GET", "HEAD", "PUT", "DELETE", "PATCH", "OPTIONS")


def method_of(value: Any) -> str | None:
    """An HttpMethod as the name, or as the number the official clients send (1 is POST).
    0 and a missing value are None, which the caller makes POST."""
    if value in (None, 0, "", "HTTP_METHOD_UNSPECIFIED"):
        return None
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 7:
        return HTTP_METHOD_NUMBERS[value - 1]
    if isinstance(value, str) and value in HTTP_METHOD_NUMBERS:
        return value
    raise bad("httpMethod is not one of the HTTP methods.")


def is_full(value: Any) -> bool:
    """A responseView of FULL, as a name or as the number 2 that the clients send."""
    return value in ("FULL", 2, "2")
