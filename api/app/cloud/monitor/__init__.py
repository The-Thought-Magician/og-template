"""Our own logs, metrics and alarms, answering the calls of Amazon, Google, Azure and Oracle.

The request decides the cloud, as for the topics and secrets services: `matches` of each part
says whether the request is its own, and the server asks the monitor before the other services.
The base gives every part the same pieces: log groups, entries and retention (logs.py), metrics,
points and their statistics (metrics.py), alarms with their history and actions (alarms.py), safe
regular expressions (patterns.py), and the limits of one read (budget.py). Every refusal the base
raises is a `Problem` with a kind, and the part names each kind in its own cloud's words.

A part is one module here (amazon.py, google.py, azure.py, oracle.py). It exports:

- `NAME`: the cloud's name, as stored in the `cloud` column.
- `matches(raw_path, query, headers) -> bool`: is this request the cloud's monitor call.
- `async answer(call: Call) -> dict | Reply`: checks the caller, then does the call in
  `call.session`, which is one transaction. Raise `Refused` or `Problem` to refuse.
- `respond(body: bytes, status: int, extra: dict, request: Request) -> Response`: the success
  reply in the cloud's headers and content type.
- `render(refused: Refused, request: Request) -> Response`: the refusal in the cloud's shape.
- `NAMES`: kind -> (error name, HTTP status), for every kind in common.KINDS.
- `INTERNAL`, `STORE`: the refusals for a crash and for a value Postgres cannot store.
- `RETENTION`: this cloud's `Rule`s for points.
- `evaluate(session, alarm, now) -> Judgement`: the alarm's state for this cloud.
- `publish`: the publisher to this cloud's own topics, or None.

Example of a part's answer that reads one group's entries, with the base's limits:

    async def answer(call: Call) -> dict | Reply:
        await auth.amazon_caller(call, "logs")  # raises Refused when the signature is wrong
        group = await logs.find_group(call.session, NAME, scope, name)
        if group is None:
            raise Problem("missing", "The log group does not exist.")
        kept, after = await logs.scan(call.session, group, keep, Budget(), limit=100)
        return {"events": [...]}
"""

import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from types import ModuleType
from typing import Any
from uuid import uuid4

from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response, StreamingResponse

from app.cloud.call import Call, Refused, Request, body_of, headers_of
from app.cloud.monitor import alarms, amazon, azure, google, logs, metrics, oracle
from app.cloud.monitor.common import Problem, Reply, Rule, Stream
from app.config import Settings

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
CLOUDS: tuple[ModuleType, ...] = (amazon, google, azure, oracle)

for part in CLOUDS:
    alarms.EVALUATORS[part.NAME] = part.evaluate
    if part.publish is not None:
        alarms.PUBLISHERS[part.NAME] = part.publish


def _cloud(raw_path: str, query: str, headers: Mapping[str, str]) -> ModuleType | None:
    return next((cloud for cloud in CLOUDS if cloud.matches(raw_path, query, headers)), None)


def claims(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the request is a monitor call of one of the four clouds."""
    return _cloud(raw_path, query, headers) is not None


def refusal(cloud: ModuleType, problem: Problem) -> Refused:
    """The part's error for a base refusal."""
    code, status = cloud.NAMES[problem.kind]
    return Refused(code, problem.message, status)


def _reply(
    cloud: ModuleType, result: dict[str, Any] | Reply | Stream, request: Request
) -> Response:
    if isinstance(result, Stream):
        return StreamingResponse(
            result.chunks,
            status_code=result.status,
            headers=result.headers,
            media_type=result.media_type,
        )
    if isinstance(result, Reply):
        body = result.body
        if isinstance(body, bytes):
            content = body
        else:
            content = b"" if body is None else json.dumps(body).encode("utf-8")
        return cloud.respond(content, result.status, result.headers, request)
    return cloud.respond(json.dumps(result).encode("utf-8"), 200, {}, request)


async def _run(
    cloud: ModuleType,
    request: Request,
    sessions: Sessions,
    settings: Settings,
    watch: Any,
) -> dict[str, Any] | Reply | Stream:
    """One call, in one transaction: committed when the part answers, undone when it refuses."""
    async with sessions.begin() as session:
        call = Call(request, session, settings, datetime.now(UTC), sessions, watch)
        return await cloud.answer(call)


async def serve(
    http: HttpRequest,
    request_id: str,
    sessions: Sessions,
    settings: Settings,
    watch: Any = None,
) -> Response:
    """Answers one monitor call in the shape of the cloud it belongs to."""
    raw_path = http.scope["raw_path"].decode("latin-1")
    query = http.scope["query_string"].decode("latin-1")
    cloud = _cloud(raw_path, query, http.headers)
    if cloud is None:
        raise ValueError("serve is only for monitor calls; check claims first.")
    request = Request(
        method=http.method,
        raw_path=raw_path,
        query=query,
        headers=headers_of(http),
        body=await body_of(http),
        request_id=request_id,
    )
    try:
        return _reply(cloud, await _run(cloud, request, sessions, settings, watch), request)
    except Refused as refused:
        return cloud.render(refused, request)
    except Problem as problem:
        return cloud.render(refusal(cloud, problem), request)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        return cloud.render(cloud.STORE, request)
    except Exception as error:
        # Only the type: a database error can quote a value.
        log.error("monitor call failed: %s", type(error).__name__)
        return cloud.render(cloud.INTERNAL, request)


async def call_json(
    raw_path: str,
    headers: Mapping[str, str],
    body: Mapping[str, Any],
    *,
    request_id: str,
    sessions: Sessions,
    settings: Settings,
) -> dict[str, Any]:
    """The same call the JSON door takes, for a call that came in another way (gRPC). The body
    is the JSON object the door would get. Returns the reply's object. A refusal is raised as
    Refused, in the part's own words."""
    cloud = _cloud(raw_path, "", headers)
    if cloud is None:
        raise Refused("NotFound", "No monitor call has this name.", 404)
    request = Request(
        method="POST",
        raw_path=raw_path,
        query="",
        headers=dict(headers),
        body=json.dumps(body).encode("utf-8"),
        request_id=request_id,
    )
    try:
        result = await _run(cloud, request, sessions, settings, None)
    except Problem as problem:
        raise refusal(cloud, problem) from None
    except DataError:
        # The same answer as the JSON door: a value Postgres cannot store is refused, not a crash.
        raise cloud.STORE from None
    except Refused:
        raise
    except Exception as error:
        # Only the type is logged: a database error can quote a value.
        log.error("monitor call failed: %s", type(error).__name__)
        raise cloud.INTERNAL from None
    if isinstance(result, Stream):
        # Only the JSON door streams; a gRPC call never asks for a stream.
        raise Refused("InvalidOperation", "This call streams; it is not a gRPC call.", 400)
    if isinstance(result, Reply):
        return dict(result.body) if isinstance(result.body, Mapping) else {}
    return result


def grpc_handlers(sessions: Sessions, settings: Settings) -> list[Any]:
    """The gRPC services the parts serve. A part that serves gRPC exports
    `grpc_services(invoke) -> list[GenericRpcHandler]`, where `invoke` is `call_json` with this
    server's sessions and settings, so each operation is written once, for the JSON door."""

    async def invoke(
        raw_path: str, headers: Mapping[str, str], body: Mapping[str, Any]
    ) -> dict[str, Any]:
        return await call_json(
            raw_path,
            headers,
            body,
            request_id=str(uuid4()),
            sessions=sessions,
            settings=settings,
        )

    handlers: list[Any] = []
    for part in CLOUDS:
        serve_grpc = getattr(part, "grpc_services", None)
        if serve_grpc is not None:
            handlers.extend(serve_grpc(invoke))
    return handlers


async def tick(sessions: Sessions, settings: Settings, now: datetime) -> datetime | None:
    """The background loop's step for alarms: evaluates the ones due. Returns when the next one
    is due, so the loop can sleep until then."""
    return await alarms.evaluate_due(sessions, settings, now)


async def expire(sessions: Sessions, now: datetime) -> None:
    """The background loop's step for retention: removes entries and points kept too long, in
    small batches, each cloud in its own transaction."""
    async with sessions.begin() as session:
        await logs.remove_expired(session, now)
    for cloud in CLOUDS:
        rules: tuple[Rule, ...] = cloud.RETENTION
        if rules:
            async with sessions.begin() as session:
                await metrics.apply_retention(session, now, rules)
