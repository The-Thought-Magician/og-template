"""CloudWatch Logs StartLiveTail: a stream that stays open until the client closes it or three hours
pass.

The answer checks the request first, so a refusal is a normal error. Then the stream starts with one
sessionStart frame. Every second it sends one sessionUpdate with the entries stamped in that second:
the newest 500 are shown, with sampled set when more matched, and at most 5,000 rows are read per
update (the oldest are dropped, as the service drops them). After three hours it sends a
SessionTimeoutException and ends. A failure after the first frame is sent as a
SessionStreamingException, because the status line has already gone out.

Not confirmed: the exact framing of exception frames (we use :message-type exception with
:exception-type, the usual event-stream form); the official page only names the objects.
Entries are matched by their timestamp, not by their ingestion time.
"""

import asyncio
import json
import logging
import struct
import uuid
import zlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.cloud.call import Refused
from app.cloud.monitor import logs
from app.cloud.monitor.amazon_base import NAME, Ctx, epoch_ms
from app.cloud.monitor.amazon_filter import compile_pattern
from app.cloud.monitor.amazon_groups import group_name, group_of, streams_of
from app.cloud.monitor.common import Problem, Stream
from app.models import CloudLogEntry

log = logging.getLogger("app.cloud")
EVENT_STREAM = "application/vnd.amazon.eventstream"
MAX_SHOWN = 500
MAX_READ = 5000
MAX_GROUPS = 10
MAX_STREAMS = 100
# The official page: one update every second, and the session ends after three hours.
TICK_SECONDS = 1.0
SESSION_LIMIT = timedelta(hours=3)


def frame(headers: dict[str, str], payload: bytes) -> bytes:
    """One event-stream message: lengths and CRCs, the headers (as strings), and the payload."""
    names = b""
    for name, value in headers.items():
        key, text = name.encode("utf-8"), value.encode("utf-8")
        names += bytes([len(key)]) + key + bytes([7]) + struct.pack(">H", len(text)) + text
    total = 12 + len(names) + len(payload) + 4
    prelude = struct.pack(">II", total, len(names))
    head = prelude + struct.pack(">I", zlib.crc32(prelude))
    message = head + names + payload
    return message + struct.pack(">I", zlib.crc32(message))


def _event_frame(kind: str, payload: dict[str, Any]) -> bytes:
    headers = {":event-type": kind, ":content-type": "application/json", ":message-type": "event"}
    return frame(headers, json.dumps(payload).encode("utf-8"))


def _exception_frame(kind: str, message: str) -> bytes:
    headers = {
        ":message-type": "exception",
        ":exception-type": kind,
        ":content-type": "application/json",
    }
    return frame(headers, json.dumps({"message": message}).encode("utf-8"))


def _event(entry: CloudLogEntry, names: dict[int, str], group: str) -> dict[str, Any]:
    return {
        "logStreamName": names.get(entry.stream_id, ""),
        "logGroupIdentifier": group,
        "message": entry.body,
        "timestamp": epoch_ms(_utc(entry.at)),
        "ingestionTime": epoch_ms(_utc(entry.received_at)),
    }


def _utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


async def start_live_tail(ctx: Ctx, body: dict[str, Any]) -> Stream:
    """Checks the request and every group, then returns the open stream. Refusals come here, before
    the first byte, so the client gets a normal error."""
    identifiers = body["logGroupIdentifiers"]
    if len(identifiers) > MAX_GROUPS:
        raise Problem("invalid", f"A live tail reads at most {MAX_GROUPS} log groups.")
    names = [group_name({"logGroupName": item}) for item in identifiers]
    if (body.get("logStreamNames") or body.get("logStreamNamePrefixes")) and len(names) != 1:
        raise Problem("invalid", "Stream names or prefixes need exactly one log group.")
    for member in ("logStreamNames", "logStreamNamePrefixes"):
        items = body.get(member) or []
        if len(items) > MAX_STREAMS:
            raise Problem("invalid", f"At most {MAX_STREAMS} items in {member}.")
        if not all(isinstance(item, str) and item for item in items):
            raise Problem("invalid", f"Each item in {member} is a name or a prefix as text.")
    pattern = body.get("logEventFilterPattern") or ""
    if not isinstance(pattern, str):
        raise Problem("invalid", "The filter pattern is text.")
    test = compile_pattern(pattern)
    for name in names:
        await group_of(ctx, name)
    sessions = ctx.call.sessions
    if sessions is None:
        raise Refused("InternalFailure", "The server cannot stream on this call.", 500)
    stream = _session(
        sessions=sessions,
        region=ctx.region,
        names=names,
        body=body,
        test=test,
        request_id=ctx.call.request.request_id,
        started=ctx.now,
        tick=TICK_SECONDS,
        limit=SESSION_LIMIT,
    )
    headers = {"x-amzn-requestid": ctx.call.request.request_id}
    return Stream(status=200, headers=headers, media_type=EVENT_STREAM, chunks=stream)


async def _session(
    *,
    sessions: async_sessionmaker,
    region: str,
    names: list[str],
    body: dict[str, Any],
    test: Any,
    request_id: str,
    started: datetime,
    tick: float,
    limit: timedelta,
) -> AsyncIterator[bytes]:
    """The frames of one session, one at a time. Each update reads the entries stamped since the
    last one. A client that hangs up ends the generator; nothing needs closing."""
    session_id = str(uuid.uuid4())
    start = {
        "requestId": request_id,
        "sessionId": session_id,
        "logGroupIdentifiers": names,
        "logStreamNames": body.get("logStreamNames") or [],
        "logStreamNamePrefixes": body.get("logStreamNamePrefixes") or [],
        "logEventFilterPattern": body.get("logEventFilterPattern") or "",
    }
    yield _event_frame("sessionStart", start)
    deadline = started + limit
    since = started
    try:
        while True:
            await asyncio.sleep(tick)
            now = datetime.now(UTC)
            if now >= deadline:
                yield _exception_frame(
                    "SessionTimeoutException", "The session was open for three hours."
                )
                return
            events, sampled = await _window(sessions, region, names, body, test, since, now)
            since = now
            yield _event_frame(
                "sessionUpdate", {"sessionMetadata": {"sampled": sampled}, "sessionResults": events}
            )
    except Exception as error:
        # Only the type is logged: a database error can quote a value.
        log.error("live tail failed: %s", type(error).__name__)
        yield _exception_frame("SessionStreamingException", "The live tail failed. Start it again.")


async def _window(
    sessions: async_sessionmaker,
    region: str,
    names: list[str],
    body: dict[str, Any],
    test: Any,
    since: datetime,
    now: datetime,
) -> tuple[list[dict[str, Any]], bool]:
    """The entries stamped in [since, now) across the groups, in time order, at most MAX_SHOWN."""
    events: list[dict[str, Any]] = []
    sampled = False
    async with sessions.begin() as session:
        for name in names:
            group = await logs.find_group(session, NAME, region, name)
            if group is None:
                raise Problem("missing", "The log group no longer exists.")
            by_id = await streams_of(session, group)
            wanted = _wanted(body, by_id)
            # One read of the newest rows, one more than an update shows, so a window that is
            # too big is known without reading on. The read is newest first.
            rows = await logs.page(
                session, group, limit=MAX_READ + 1, start=since, end=now, newest_first=True
            )
            if len(rows) > MAX_READ:
                sampled = True
                rows = rows[:MAX_READ]
            # Time order, oldest first, so the newest are the last ones.
            rows.reverse()
            found = [
                row
                for row in rows
                if (wanted is None or row.stream_id in wanted) and test(row.body)
            ]
            events += [_event(entry, by_id, name) for entry in found]
    events.sort(key=lambda event: event["timestamp"])
    if len(events) > MAX_SHOWN:
        sampled = True
        events = events[-MAX_SHOWN:]
    return events, sampled


def _wanted(body: dict[str, Any], by_id: dict[int, str]) -> set[int] | None:
    if body.get("logStreamNames"):
        names = set(body["logStreamNames"])
        return {sid for sid, name in by_id.items() if name in names}
    if body.get("logStreamNamePrefixes"):
        prefixes = tuple(body["logStreamNamePrefixes"])
        return {sid for sid, name in by_id.items() if name.startswith(prefixes)}
    return None
