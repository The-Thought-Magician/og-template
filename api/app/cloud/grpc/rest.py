"""gRPC calls answered by a part's REST answer, for the parts whose gRPC tables map each method to
the REST call it means (API Gateway, Certificate Manager and Cloud Run, and the operations of the
Google parts).

A gRPC call is turned into the REST method, path, query and JSON body it means (`form`), and then
runs in one transaction of its own, signed in and checked by the part's `serve` exactly as the REST
door does. The reply is the JSON object the REST door sends, which `calls` turns into the response
message. A refusal is raised as Refused, and calls.py ends the gRPC call with the matching status.
"""

import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from google.protobuf import json_format
from google.protobuf.message import Message
from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request
from app.cloud.grpc import calls
from app.config import Settings

log = logging.getLogger("app.cloud")

# The REST method, path, query string and JSON body that a gRPC method with this JSON body means.
Form = Callable[[str, Mapping[str, Any]], tuple[str, str, str, dict[str, Any]]]
# The part's answer to one REST call, in its own words; a refusal is raised as Refused.
Serve = Callable[[Call], Awaitable[Response]]


async def run(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    serve: Serve,
    *,
    method: str,
    raw_path: str,
    query: str,
    headers: Mapping[str, str],
    body: dict[str, Any],
    store: Refused,
    internal: Refused,
) -> dict[str, Any]:
    """One REST call in one transaction: answered by `serve`, and its JSON reply returned. A
    database value that Postgres cannot store is `store`; any other crash is logged by its type
    only, and is `internal`."""
    request = Request(
        method=method,
        raw_path=raw_path,
        query=query,
        headers=dict(headers),
        body=json.dumps(body).encode("utf-8"),
        request_id=str(uuid4()),
    )
    try:
        async with sessions.begin() as session:
            call = Call(request, session, settings, datetime.now(UTC), sessions, None)
            response = await serve(call)
    except DataError:
        raise store from None
    except Refused:
        raise
    except Exception as error:
        # Only the type is logged: a database error can quote a value.
        log.error("gRPC call failed: %s", type(error).__name__)
        raise internal from None
    raw = bytes(response.body)
    return json.loads(raw) if raw else {}


def invoke(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    form: Form,
    serve: Serve,
    *,
    store: Refused,
    internal: Refused,
) -> calls.Invoke:
    """The `invoke` that calls.py's services take: it maps the gRPC path to its REST call, and
    runs that call with the metadata of the gRPC call."""

    async def call(path: str, headers: Mapping[str, str], body: dict[str, Any]) -> dict[str, Any]:
        method, raw_path, query, payload = form(path, body)
        return await run(
            sessions,
            settings,
            serve,
            method=method,
            raw_path=raw_path,
            query=query,
            headers=headers,
            body=payload,
            store=store,
            internal=internal,
        )

    return call


ANY = "google.protobuf.Any"


def message_of(
    reply: Mapping[str, Any], cls: type[Message], packed: Mapping[str, type[Message]]
) -> Message:
    """The response message of one JSON reply. Each Any field is packed from its JSON object as
    the class `packed` names for that field (an operation's metadata or response, for example); the
    object's "@type" is used when it has one, else the class's full name. An Any field with no class
    in `packed` is left empty. The other fields are parsed as they are, and unknown ones are
    ignored."""
    anys = [
        field.name
        for field in cls.DESCRIPTOR.fields
        if field.message_type is not None and field.message_type.full_name == ANY
    ]
    plain = {key: item for key, item in reply.items() if key not in anys}
    message = json_format.ParseDict(plain, cls(), ignore_unknown_fields=True)
    for name in anys:
        value = reply.get(name)
        if not isinstance(value, Mapping):
            continue
        inner_cls = packed.get(name)
        if inner_cls is None:
            continue
        url = str(value.get("@type") or f"type.googleapis.com/{inner_cls.DESCRIPTOR.full_name}")
        body = {key: item for key, item in value.items() if key != "@type"}
        inner = json_format.ParseDict(body, inner_cls(), ignore_unknown_fields=True)
        target = getattr(message, name)
        target.type_url, target.value = url, inner.SerializeToString()
    return message
