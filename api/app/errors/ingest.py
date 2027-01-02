"""The two addresses an SDK sends errors to, with the calls of Sentry's protocol.

POST /api/<number>/envelope/ takes an envelope. POST /api/<number>/store/ takes one event.
Both answer 404 when errors are off. A refused request gets a plain sentence.
Session, transaction, attachment and other items are accepted and not kept, see
docs/deploy/errors.md.
"""

import asyncio
import json
import re
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select

from app.config import AppSettings
from app.db import Session
from app.errors import envelope, forward, grouping, keys, store
from app.errors.tables_errors import ErrorProject

NUMBER = re.compile(r"[1-9][0-9]{0,18}")
BIGINT_MAX = 2**63 - 1

router = APIRouter()


def _refuse(error: Exception) -> HTTPException:
    if isinstance(error, envelope.TooLarge):
        return HTTPException(413, str(error))
    if isinstance(error, envelope.Unsupported):
        return HTTPException(415, str(error))
    return HTTPException(400, str(error))


async def _body(request: Request, settings: AppSettings) -> bytes:
    """Reads the body, stopping as soon as it is larger than the limit."""
    limit = settings.errors_max_body_bytes
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(413, "The body is too large.")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise HTTPException(413, "The body is too large.")
        chunks.append(chunk)
    return b"".join(chunks)


async def _project(session: Session, project_number: str, key: str) -> ErrorProject:
    # A number that is no project, or too big for a bigint, is refused like an unknown project.
    number = int(project_number) if NUMBER.fullmatch(project_number) else 0
    project = None
    if 0 < number <= BIGINT_MAX:
        project = await session.scalar(
            select(ErrorProject).where(
                ErrorProject.number == number,
                ErrorProject.public_key == key,
                ErrorProject.revoked_at.is_(None),
            )
        )
    if project is None:
        raise HTTPException(403, "This project key does not work here.")
    return project


def _limited(request: Request, project: ErrorProject, count: int) -> None:
    window = request.app.state.errors_limit
    for _ in range(count):
        if not window.take(str(project.id)):
            raise HTTPException(429, "Too many events for this project for now.")


async def _keep(
    session: Session,
    settings: AppSettings,
    project: ErrorProject,
    events: list[dict[str, Any]],
) -> list[str]:
    now = datetime.now(UTC)
    ids: list[str] = []
    for payload in events:
        try:
            record = grouping.normalize(payload, now)
        except envelope.Malformed as error:
            raise HTTPException(400, str(error)) from error
        await store.save(session, project.id, record, settings.errors_keep_per_group, now)
        ids.append(record.event_id)
    return ids


def _forward(request: Request, settings: AppSettings, body: bytes) -> None:
    if not settings.errors_forward_dsn:
        return
    task = asyncio.create_task(
        forward.send(request.app.state.http, settings.errors_forward_dsn, body)
    )
    request.app.state.turns.add(task)
    task.add_done_callback(request.app.state.turns.discard)


@router.post("/api/{project_number}/envelope/")
async def post_envelope(
    project_number: str, request: Request, session: Session, settings: AppSettings
) -> dict[str, Any]:
    if not settings.errors_enabled:
        raise HTTPException(404, "Not Found")
    raw = await _body(request, settings)
    try:
        body = envelope.decode(
            raw,
            request.headers.get("content-encoding", ""),
            settings.errors_max_inflated_bytes,
        )
        header, found = envelope.items(body)
        dsn = keys.envelope_header_dsn(header)
        key = keys.one_key(request, dsn)
    except keys.Refused as error:
        raise HTTPException(403, str(error)) from error
    except (envelope.Malformed, envelope.TooLarge, envelope.Unsupported) as error:
        raise _refuse(error) from error
    project = await _project(session, project_number, key)
    events = [_payload(item) for item in found if item.type in envelope.EVENT_TYPES]
    _limited(request, project, len(events))
    ids = await _keep(session, settings, project, events)
    _forward(request, settings, body)
    return {"id": ids[0]} if ids else {}


@router.post("/api/{project_number}/store/")
async def post_store(
    project_number: str, request: Request, session: Session, settings: AppSettings
) -> dict[str, Any]:
    if not settings.errors_enabled:
        raise HTTPException(404, "Not Found")
    raw = await _body(request, settings)
    try:
        body = envelope.decode(
            raw,
            request.headers.get("content-encoding", ""),
            settings.errors_max_inflated_bytes,
        )
        payload = envelope.store_event(body)
        key = keys.one_key(request)
    except keys.Refused as error:
        raise HTTPException(403, str(error)) from error
    except (envelope.Malformed, envelope.TooLarge, envelope.Unsupported) as error:
        raise _refuse(error) from error
    project = await _project(session, project_number, key)
    _limited(request, project, 1)
    ids = await _keep(session, settings, project, [payload])
    _forward(request, settings, _as_envelope(payload))
    return {"id": ids[0]}


def _payload(item: envelope.Item) -> dict[str, Any]:
    try:
        return envelope.event_json(item.payload)
    except envelope.Malformed as error:
        raise HTTPException(400, str(error)) from error


def _as_envelope(payload: dict[str, Any]) -> bytes:
    """The store body as one envelope, so that the forwarder sends one shape only."""
    text = json.dumps(payload).encode()
    header = json.dumps({"event_id": payload.get("event_id")}).encode()
    item = json.dumps({"type": "event", "length": len(text)}).encode()
    return b"\n".join([header, item, text])
