"""Firestore's Listen: watched documents and queries, as a stream of the JSON form of its messages.

The gRPC server calls `listen(sessions, settings, caller, requests)`. `requests` is an async
iterator of the client's ListenRequest messages; the result is an async iterator of ListenResponse
messages. The server reads the requests and sends the answers as they come.

Every target is read again on each poll, in its own transaction, and the answer is compared with
what was sent before. So a change is never missed, because no window of time is assumed: a write
that commits late is still seen by the next poll. The cost is that a target is read on every poll,
so a watch is for a small set of documents or queries; the scan limit applies to each read.

A resumed target (one sent with a resume token) gets a reset and a fresh snapshot, which is always
correct. Resume tokens are therefore only a time stamp, and are not needed to continue.
"""

import asyncio
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.call import Call, Refused, Request
from app.cloud.data import google_documents as docs
from app.cloud.data import google_names as n
from app.cloud.data import google_query as query
from app.cloud.data import google_values as v
from app.cloud.data.google_names import Scope
from app.cloud.data.settings_google import load as load_settings
from app.cloud.data.tables_google import FirestoreDocument
from app.config import Settings

POLL_SECONDS = 1.0
# The most targets one stream may watch, so that one client cannot make the server read without end.
MAX_TARGETS = 100
END = object()
ADD, REMOVE, CURRENT, RESET, NO_CHANGE = "ADD", "REMOVE", "CURRENT", "RESET", "NO_CHANGE"


@dataclass
class Target:
    target_id: int
    database: str
    parent: str | None
    structured: dict[str, Any] | None
    names: list[str]
    once: bool
    # The last state sent: document name to its update time, as text.
    seen: dict[str, str] = field(default_factory=dict)
    snapshot_sent: bool = False


def _request() -> Request:
    return Request(method="POST", raw_path="", query="", headers={}, body=b"", request_id="listen")


def _target_change(kind: str, ids: Iterable[int], **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"targetChangeType": kind, "targetIds": list(ids), **extra}
    return {"targetChange": body}


def _target(message: dict[str, Any], targets: dict[int, Target], caller: Scope) -> Target:
    """A new target from an addTarget message. It is checked against the caller's name prefix."""
    spec = message.get("addTarget") or {}
    target_id = spec.get("targetId")
    if not isinstance(target_id, int) or target_id <= 0:
        raise n.bad("A target ID is a positive number.")
    if target_id in targets:
        raise Refused("ALREADY_EXISTS", "This target ID is already watched on this stream.", 409)
    if len(targets) >= MAX_TARGETS:
        raise Refused("RESOURCE_EXHAUSTED", f"A stream watches at most {MAX_TARGETS} targets.", 429)
    if "query" in spec:
        body = spec["query"]
        parent = body.get("parent", "")
        database = n.database_of(parent)
        docs.may_use(caller, database)
        structured = body.get("structuredQuery") or {}
        return Target(target_id, database, parent, structured, [], bool(spec.get("once")))
    if "documents" in spec:
        names = list((spec["documents"] or {}).get("documents") or [])
        if not names:
            raise n.bad("A documents target names at least one document.")
        database = n.database_of(names[0])
        for name in names:
            database_of_name, _ = n.check_document_name(name)
            if database_of_name != database:
                raise n.bad("All documents of one target are in one database.")
        docs.may_use(caller, database)
        return Target(target_id, database, None, None, names, bool(spec.get("once")))
    raise n.bad("A target is a query or a list of documents.")


def _apply(
    message: dict[str, Any], targets: dict[int, Target], caller: Scope
) -> list[dict[str, Any]]:
    """Adds or removes a target from a request, and answers at once what the change says."""
    if "addTarget" in message:
        target = _target(message, targets, caller)
        targets[target.target_id] = target
        out = [_target_change(ADD, [target.target_id])]
        if (message["addTarget"] or {}).get("resumeToken"):
            out.append(_target_change(RESET, [target.target_id]))
        return out
    if "removeTarget" in message:
        target_id = message["removeTarget"]
        if target_id not in targets:
            raise Refused("NOT_FOUND", "This target is not watched on this stream.", 404)
        del targets[target_id]
        return [_target_change(REMOVE, [target_id])]
    raise n.bad("A listen request adds or removes a target.")


async def _current(
    session: AsyncSession, settings: Settings, caller: Scope, target: Target
) -> dict[str, FirestoreDocument]:
    """The documents the target holds now, by name, read in the given transaction."""
    call = Call(_request(), session, settings, datetime.now(UTC))
    if target.structured is not None:
        rows = await query._matching(call, target.database, target.parent or "", target.structured)
        return {row.name: row for row in rows}
    found: dict[str, FirestoreDocument] = {}
    for name in target.names:
        row = await docs.row_of(session, target.database, name)
        if row is not None:
            found[name] = row
    return found


async def _poll_one(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    caller: Scope,
    target: Target,
) -> list[dict[str, Any]]:
    """What changed for one target since the last poll, in its own transaction."""
    out: list[dict[str, Any]] = []
    now = datetime.now(UTC)
    now_text = v.time_text(now)
    async with sessions.begin() as session:
        rows = await _current(session, settings, caller, target)
        for name, row in rows.items():
            stamp = v.time_text(row.update_time)
            if target.seen.get(name) != stamp:
                out.append(
                    {
                        "documentChange": {
                            "document": docs.doc_json(row),
                            "targetIds": [target.target_id],
                        }
                    }
                )
        gone = [name for name in target.seen if name not in rows]
        for name in gone:
            exists = await docs.row_of(session, target.database, name) is not None
            if exists:
                out.append(
                    {
                        "documentRemove": {
                            "document": name,
                            "removedTargetIds": [target.target_id],
                            "readTime": now_text,
                        }
                    }
                )
            else:
                out.append(
                    {
                        "documentDelete": {
                            "document": name,
                            "removedTargetIds": [target.target_id],
                            "readTime": now_text,
                        }
                    }
                )
    target.seen = {name: v.time_text(row.update_time) for name, row in rows.items()}
    token = v.b64_text(f"listen:{now_text}".encode())
    first = not target.snapshot_sent
    if first:
        target.snapshot_sent = True
        out.append(
            _target_change(CURRENT, [target.target_id], readTime=now_text, resumeToken=token)
        )
    if out:
        # A NO_CHANGE with no target ids ends a consistent state. The official clients push a
        # snapshot only when it comes, so each batch of changes is closed by one.
        out.append(_target_change(NO_CHANGE, [], readTime=now_text, resumeToken=token))
    if first and target.once:
        out.append(_target_change(REMOVE, [target.target_id]))
    return out


async def _read_requests(requests: AsyncIterator[dict[str, Any]], inbox: asyncio.Queue) -> None:
    """Moves the client's requests into the inbox, and the end or the error last."""
    try:
        async for message in requests:
            await inbox.put(message)
    except Exception as error:
        await inbox.put(error)
        return
    await inbox.put(END)


async def listen(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    caller: Scope,
    requests: AsyncIterator[dict[str, Any]],
) -> AsyncIterator[dict[str, Any]]:
    """The answers of one Listen stream, as messages."""
    if not load_settings().google_data_enabled:
        raise Refused(
            "UNAVAILABLE",
            "Firestore and Bigtable calls are off on this server. The owner turns them on with "
            "GOOGLE_DATA_ENABLED=true.",
            503,
        )
    inbox: asyncio.Queue[Any] = asyncio.Queue()
    reader = asyncio.create_task(_read_requests(requests, inbox))
    targets: dict[int, Target] = {}
    try:
        while True:
            try:
                item = await asyncio.wait_for(inbox.get(), POLL_SECONDS)
            except TimeoutError:
                item = None
            if item is END:
                return
            if isinstance(item, Exception):
                raise item
            if item is not None:
                for out in _apply(item, targets, caller):
                    yield out
            for target in list(targets.values()):
                for out in await _poll_one(sessions, settings, caller, target):
                    yield out
                if target.once and target.snapshot_sent:
                    targets.pop(target.target_id, None)
    finally:
        reader.cancel()
