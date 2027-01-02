"""Turns one event from an SDK into the record we keep, and decides which group it joins.

Events that share a fingerprint are one group. The fingerprint is the SDK's own list when it sent
one (with "{{ default }}" for our default), else the exception type and the last app frame. The
text is cleaned with app/redact.py, and tag names that look private are hidden.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.errors.envelope import Malformed
from app.redact import PRIVATE_NAME, SECRET, clean

LEVELS = frozenset({"fatal", "error", "warning", "info", "debug"})
DEFAULT_MARK = "{{ default }}"
FRAMES = 30
TAGS = 50
TEXT = 2000
TITLE = 300
KEEP_FRAMES = 10
# The keys of a frame that are kept. Paths of the machine and local variables are left out.
FRAME_KEYS = ("filename", "module", "function", "lineno", "in_app")
# Numbers in a message are replaced, so that an id in the text cannot split one group into many.
VARIES = re.compile(r"\b(0x[0-9a-fA-F]+|\d+)\b")


@dataclass(frozen=True)
class Record:
    event_id: str
    occurred_at: datetime
    level: str
    release: str | None
    environment: str | None
    message: str
    fingerprint: str
    title: str
    kind: str
    culprit: str
    data: dict[str, Any] = field(default_factory=dict)
    size: int = 0


def _text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return clean(value)[:limit]


def _time(value: object, now: datetime) -> datetime:
    try:
        if isinstance(value, int | float) and not isinstance(value, bool):
            return datetime.fromtimestamp(float(value), UTC)
        if isinstance(value, str):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed
    except (ValueError, OverflowError, OSError):
        pass
    return now


def event_id(payload: dict[str, Any]) -> str:
    """The 32 hex digits of the event, made when the SDK did not send one."""
    value = payload.get("event_id")
    if value is None:
        return hashlib.md5(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    if not isinstance(value, str):
        raise Malformed("The event_id is not text.")
    digits = value.replace("-", "").lower()
    if not re.fullmatch(r"[0-9a-f]{32}", digits):
        raise Malformed("The event_id is not 32 hex digits.")
    return digits


def _values(payload: dict[str, Any]) -> list[dict[str, Any]]:
    exception = payload.get("exception")
    values = exception.get("values") if isinstance(exception, dict) else None
    if not isinstance(values, list):
        return []
    return [value for value in values if isinstance(value, dict)]


def _frames(value: dict[str, Any]) -> list[dict[str, Any]]:
    stack = value.get("stacktrace")
    frames = stack.get("frames") if isinstance(stack, dict) else None
    if not isinstance(frames, list):
        return []
    kept = []
    for frame in [item for item in frames if isinstance(item, dict)][-FRAMES:]:
        kept.append({key: frame[key] for key in FRAME_KEYS if key in frame})
    return kept


def _app_frame(frames: list[dict[str, Any]]) -> dict[str, Any]:
    """The last frame in the app's own code, or the last frame when none is marked as app's."""
    for frame in reversed(frames):
        if frame.get("in_app") is True:
            return frame
    return frames[-1] if frames else {}


def _where(frame: dict[str, Any]) -> str:
    name = frame.get("function") or "?"
    place = frame.get("module") or frame.get("filename") or "?"
    return f"{place} {name}"[:TITLE]


def _default_key(kind: str, frame: dict[str, Any], message: str) -> str:
    if kind != "message":
        return f"{kind}|{_where(frame)}"
    return "message|" + VARIES.sub("#", message)[:200]


def _fingerprint(payload: dict[str, Any], default: str) -> str:
    custom = payload.get("fingerprint")
    if not isinstance(custom, list) or not custom:
        return default
    parts = [default if part == DEFAULT_MARK else str(part)[:200] for part in custom[:20]]
    return "|".join(parts)


def _tags(payload: dict[str, Any]) -> dict[str, str]:
    raw = payload.get("tags")
    pairs = raw.items() if isinstance(raw, dict) else []
    if isinstance(raw, list):
        pairs = [(item[0], item[1]) for item in raw if isinstance(item, list) and len(item) == 2]
    tags: dict[str, str] = {}
    for name, value in list(pairs)[:TAGS]:
        key = str(name)[:64]
        tags[key] = SECRET if PRIVATE_NAME.search(key) else _text(str(value), 200)
    return tags


def _message(payload: dict[str, Any]) -> str:
    entry = payload.get("logentry")
    plain = payload.get("message")
    if not isinstance(plain, str) and isinstance(entry, dict):
        plain = entry.get("message")
    return _text(plain, TEXT)


def normalize(payload: dict[str, Any], now: datetime) -> Record:
    """The record of one event, with at most KEEP_FRAMES frames of its last exception."""
    values = _values(payload)
    last = values[-1] if values else {}
    # With no exception, the event's own stack (if any) is the only one kept.
    frames = _frames(last) if values else _frames(payload)
    message = _message(payload)
    kind = _text(last.get("type"), 200) or ("message" if not values else "error")
    frame = _app_frame(frames)
    default = hashlib.sha256(_default_key(kind, frame, message).encode()).hexdigest()
    fingerprint = hashlib.sha256(_fingerprint(payload, default).encode()).hexdigest()
    value = _text(last.get("value"), TEXT)
    title = f"{kind}: {value}"[:TITLE] if values else (message or "Event")[:TITLE]
    raw_level = payload.get("level")
    level = raw_level if isinstance(raw_level, str) and raw_level in LEVELS else "error"
    release = _text(payload.get("release"), 120) or None
    environment = _text(payload.get("environment"), 64) or None
    data: dict[str, Any] = {
        "exception": (
            {"type": kind, "value": value, "frames": frames[-KEEP_FRAMES:]} if values else None
        ),
        "tags": _tags(payload),
    }
    if not values and frames:
        data["frames"] = frames[-KEEP_FRAMES:]
    body = json.dumps(data)
    return Record(
        event_id=event_id(payload),
        occurred_at=_time(payload.get("timestamp"), now),
        level=level,
        release=release,
        environment=environment,
        message=message,
        fingerprint=fingerprint,
        title=title,
        kind=kind,
        culprit=_where(frame) if frame else "",
        data=data,
        size=len(body),
    )
