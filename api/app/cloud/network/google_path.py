"""Reads the address of a Google network call. A route table lists each call as a method, a
pattern and a handler. In a pattern a `*` takes one segment, as a name, and any other word must
match exactly. A verb such as `:cancel` is the last segment's suffix and is matched on its own.

    ("GET", "projects/*/managedZones/*", get_zone)

The names a pattern takes come back in order, decoded, as `Route.names`."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, unquote

from app.cloud.call import Call

MAX_SEGMENTS = 16


@dataclass(frozen=True)
class Route:
    """What a handler gets: the names its pattern took, and the verb of the address if any."""

    names: list[str]
    verb: str
    method: str


Handler = Callable[[Call, Any, Route], Awaitable[dict[str, Any]]]
Table = list[tuple[str, str, Handler]]


def split(raw_path: str, prefix: str) -> tuple[list[str], str] | None:
    """The decoded segments after `prefix` and the verb of the last one, or None when the address
    is not under `prefix`. Too many segments are not read at all."""
    if not raw_path.startswith(prefix):
        return None
    rest = raw_path[len(prefix) :]
    head, _, last = rest.rpartition("/")
    name, _, verb = last.partition(":")
    text = f"{head}/{name}" if head else name
    segments = [unquote(part) for part in text.split("/")] if text else []
    if len(segments) > MAX_SEGMENTS or any(part == "" for part in segments):
        return None
    return segments, verb


def capture(pattern: str, segments: list[str]) -> list[str] | None:
    """The names a pattern takes from the segments, or None when they do not match."""
    parts = pattern.split("/")
    if len(parts) != len(segments):
        return None
    names: list[str] = []
    for part, segment in zip(parts, segments, strict=True):
        if part == "*":
            names.append(segment)
        elif part != segment:
            return None
    return names


def find(table: Table, method: str, segments: list[str], verb: str) -> tuple[Handler, Route] | None:
    """The first route whose method, pattern and verb all match, with its names."""
    for route_method, pattern, handler in table:
        if route_method != method:
            continue
        pattern, _, wanted = pattern.partition(":")
        if wanted != verb:
            continue
        names = capture(pattern, segments)
        if names is not None:
            return handler, Route(names, verb, method)
    return None


def params(query: str) -> dict[str, str]:
    """The query parameters; a repeated one keeps its first value."""
    out: dict[str, str] = {}
    for key, value in parse_qsl(query, keep_blank_values=True)[:64]:
        out.setdefault(key, value)
    return out
