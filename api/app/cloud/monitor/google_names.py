"""Google's resource names, timestamps, page tokens and page sizes, for the parts of the Google
monitor. Names are `projects/P/...`, `organizations/O/...`, `folders/F/...` or
`billingAccounts/B/...`. A log id is percent-encoded in a URL, so `app/web` is sent as `app%2Fweb`.
"""

import base64
import hashlib
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, unquote

from app.cloud.monitor.common import Problem

PARENT = re.compile(r"^(projects|organizations|folders|billingAccounts)/[^/\s]+$")
# The fraction of a time is kept to microseconds, as Python reads it; Google sends nanoseconds.
_FRACTION = re.compile(r"\.(\d+)")
# A name may be 1000 characters at most, which keeps a client from sending a huge one.
MAX_NAME = 1000
MAX_PAGE = 1000
DEFAULT_PAGE = 50


def parent_of(name: str) -> str:
    """`projects/P` from `projects/P/logs/ID`. Refuses a name with no parent."""
    if len(name) > MAX_NAME:
        raise Problem("too_large", "The name is too long.")
    parts = name.split("/")
    if len(parts) < 2 or not PARENT.match("/".join(parts[:2])):
        raise Problem(
            "invalid", f"The name {name!r} does not start with projects, folders or organizations."
        )
    return "/".join(parts[:2])


def split_name(name: str, collection: str) -> tuple[str, str]:
    """(parent, id) of `projects/P/<collection>/ID`. Refuses any other shape."""
    parent = parent_of(name)
    rest = name[len(parent) :].split("/")
    if len(rest) != 3 or rest[0] != "" or rest[1] != collection or not rest[2]:
        raise Problem("invalid", f"The name must look like {parent}/{collection}/ID.")
    return parent, rest[2]


def split_topic(name: str) -> tuple[str, str]:
    """(project, topic) of `projects/P/topics/T`, the name a channel or an action gives."""
    project, topic = split_name(name, "topics")
    return project[len("projects/") :], topic


def log_name(parent: str, log_id: str) -> str:
    """The full log name: `projects/P/logs/ID`, with the id percent-encoded."""
    return f"{parent}/logs/{quote(log_id, safe='')}"


def log_id_of(name: str) -> tuple[str, str]:
    """(parent, log id) of a log name. The id is decoded, so `app%2Fweb` is `app/web`."""
    parent = parent_of(name)
    rest = name[len(parent) :]
    if not rest.startswith("/logs/"):
        raise Problem("invalid", "The log name must have /logs/ after its parent.")
    log_id = unquote(rest[len("/logs/") :])
    if not log_id:
        raise Problem("invalid", "The log name has no log id.")
    return parent, log_id


def rfc3339(at: datetime) -> str:
    """A time as Google writes it: UTC, with a Z."""
    return at.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def moment(text: Any) -> datetime:
    """A time from a client, in RFC 3339 with up to nine fraction digits. Refuses anything else."""
    if not isinstance(text, str) or len(text) > 64:
        raise Problem("invalid", "A time must be an RFC 3339 text.")
    body = _FRACTION.sub(lambda m: "." + (m.group(1) + "000000")[:6], text, count=1)
    body = body.replace("z", "Z")
    if body.endswith("Z"):
        body = body[:-1] + "+00:00"
    try:
        value = datetime.fromisoformat(body)
    except ValueError:
        raise Problem("invalid", f"{text!r} is not an RFC 3339 time.") from None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def page_size(value: Any, default: int = DEFAULT_PAGE, cap: int = MAX_PAGE) -> int:
    """A page size from a client: missing is the default, a negative number is refused, and
    anything over the cap is the cap."""
    if value is None or value == "":
        return default
    try:
        size = int(value)
    except (TypeError, ValueError):
        raise Problem("invalid", "pageSize must be a whole number.") from None
    if size < 0:
        raise Problem("invalid", "pageSize may not be negative.")
    return min(size or default, cap)


def page_tag(*parts: Any) -> str:
    """A short tag of what a list asked for. A page token is good only for the same request."""
    raw = json.dumps(parts, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def take_page(items: list[Any], size: int, token: Any, tag: str) -> tuple[list[Any], str | None]:
    """One page of `items` from the position in `token`, and the token of the next page, if any."""
    position = unseal(token)
    start = 0
    if position:
        if (
            position.get("for") != tag
            or not isinstance(position.get("at"), int)
            or position["at"] < 0
        ):
            raise Problem("invalid", "The page token is not for this list.")
        start = position["at"]
    more = start + size < len(items)
    return items[start : start + size], seal({"at": start + size, "for": tag}) if more else None


def seal(data: dict[str, Any]) -> str:
    """A page token: the position, as JSON in URL-safe base64. Not secret, and not trusted."""
    raw = json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def unseal(token: Any) -> dict[str, Any]:
    """The position in a page token. An empty token is an empty position; a bad one is refused."""
    if not token:
        return {}
    if not isinstance(token, str) or len(token) > 2048:
        raise Problem("invalid", "The page token is not valid.")
    try:
        padded = token + "=" * (-len(token) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except (ValueError, UnicodeError):
        raise Problem("invalid", "The page token is not valid.") from None
    if not isinstance(data, dict):
        raise Problem("invalid", "The page token is not valid.")
    return data


def flag(value: Any) -> bool:
    """A boolean from a client's JSON: only true and false are accepted, and missing is false."""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    raise Problem("invalid", "A flag must be true or false.")


def text_of(body: Mapping[str, Any], key: str, *, required: bool = False, limit: int = 8000) -> str:
    """A string field from a client's body. Missing is '' unless required; too long is refused."""
    value = body.get(key)
    if value is None:
        if required:
            raise Problem("invalid", f"{key} is required.")
        return ""
    if not isinstance(value, str):
        raise Problem("invalid", f"{key} must be text.")
    if len(value) > limit:
        raise Problem("too_large", f"{key} is longer than {limit} characters.")
    if required and not value:
        raise Problem("invalid", f"{key} is required.")
    return value


def mask_of(text: str | None) -> list[str] | None:
    """The field names of an updateMask, or None when the mask is empty (a full replace)."""
    if not text:
        return None
    names = [part.strip() for part in text.split(",") if part.strip()]
    if not names or len(names) > 50:
        raise Problem("invalid", "updateMask must name one to fifty fields.")
    return names
