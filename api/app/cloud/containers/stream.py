"""Docker's two stream formats: framed output (logs, exec) and JSON lines (pulls, loads, builds)."""

from __future__ import annotations

import json
from typing import Any

from app.cloud.containers.errors import ContainerError


def demux(raw: bytes, limit: int) -> bytes:
    """Join the output of framed logs. Each frame is an 8-byte header, then its size as a big-endian
    number.

    A frame cut short at the end is dropped, because the log tail may start or stop mid-frame.
    """
    out = bytearray()
    pos = 0
    while pos + 8 <= len(raw) and len(out) < limit:
        size = int.from_bytes(raw[pos + 4 : pos + 8], "big")
        end = pos + 8 + size
        if end > len(raw):
            break
        out += raw[pos + 8 : end]
        pos = end
    return bytes(out[:limit])


def json_lines(text: str) -> list[dict[str, Any]]:
    """Each line is one JSON object. A line that is not JSON means we cannot tell what happened, so
    we stop."""
    items: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            raise ContainerError(
                "The container service sent an answer we could not read."
            ) from None
        if isinstance(item, dict):
            items.append(item)
    return items


def stream_error(items: list[dict[str, Any]]) -> str | None:
    """Docker reports a failed pull or build inside the stream, with a 200 status, so we look for
    it."""
    for item in items:
        err = item.get("error")
        detail = item.get("errorDetail")
        if not err and isinstance(detail, dict):
            err = detail.get("message")
        if err:
            return str(err)[:200]
    return None


def check_stream(items: list[dict[str, Any]], action: str) -> None:
    err = stream_error(items)
    if err:
        raise ContainerError(f"Could not {action}: {err}")
