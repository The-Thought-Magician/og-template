"""Firestore's Write stream, live: each request the client sends is one commit, answered at once.

The gRPC server calls `write(sessions, caller, requests)`. `requests` is an async iterator
of the client's WriteRequest messages; the result is an async iterator of WriteResponse messages.
The first request names the database and gets the handshake answer (the stream ID and the first
token). A request with writes is applied in its own transaction, with the names it writes locked,
so two writers on one document take turns, and its answer is sent before the next request is read.
"""

import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.data import google_documents as docs
from app.cloud.data import google_names as n
from app.cloud.data import google_txn as txn
from app.cloud.data import google_values as v
from app.cloud.data.google_names import Scope


def _stream_token(step: int) -> str:
    return v.b64_text(f"stream-{step}".encode())


async def _apply_one(
    sessions: async_sessionmaker[AsyncSession], database: str, writes: list[dict[str, Any]]
) -> dict[str, Any]:
    """One request's writes as one commit, in a transaction of their own."""
    now = datetime.now(UTC)
    async with sessions.begin() as session:
        await txn.lock_names(session, database, docs._names_of(writes))
        results = [await docs.apply_write(session, database, w, now) for w in writes]
    return {"writeResults": results, "commitTime": v.time_text(now)}


async def write(
    sessions: async_sessionmaker[AsyncSession],
    caller: Scope,
    requests: AsyncIterator[dict[str, Any]],
) -> AsyncIterator[dict[str, Any]]:
    """The answers of one Write stream, as messages, one per request that has writes."""
    step = 0
    stream_id: str | None = None
    database: str | None = None
    async for request in requests:
        if database is None:
            database = n.database_of(request.get("database", ""))
            docs.may_use(caller, database)
            stream_id = secrets.token_urlsafe(12)
            yield {"streamId": stream_id, "streamToken": _stream_token(0)}
        writes = request.get("writes", [])
        if not writes:
            continue
        step += 1
        answer = await _apply_one(sessions, database, writes)
        yield {"streamId": stream_id, "streamToken": _stream_token(step), **answer}
