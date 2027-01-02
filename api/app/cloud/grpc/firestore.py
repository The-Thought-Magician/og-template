"""Firestore over gRPC: google.firestore.v1.Firestore and google.firestore.admin.v1.FirestoreAdmin,
answered by the same handlers as the REST door. The admin's operations are served by operations.py,
which serves google.longrunning.Operations for every part.

The services, their methods and the stream kind of each come from the tables in
google_tables_firestore_services.py, and the messages from google_tables_firestore*.py; all are
written from the published .proto files. A call's message becomes the JSON object the handlers read
(json_format's canonical names), and the handler's answer becomes the response message. Each call
signs in with its own metadata, in its own transaction, and checks the key's name prefix, as the
REST door does. A refusal ends the call with the gRPC status named by its code, or else by its HTTP
status; a method the REST door refuses by name is refused the same way here.

Unary calls answer once. RunQuery, BatchGetDocuments, RunAggregationQuery and ExecutePipeline are
server streams: their answer is a list, and each item is sent as one message. Listen and Write are
streams in both directions, as in firestore_streams.py's docstring of google_listen and
google_write; the sign-in of a stream is checked once, when it opens.
"""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from typing import Any
from uuid import uuid4

import grpc
from google.protobuf import any_pb2, empty_pb2, json_format
from google.protobuf.message import Message
from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud import auth
from app.cloud.call import Call, Refused, Request
from app.cloud.data import google as data_google
from app.cloud.data import google_firestore as firestore
from app.cloud.data import google_fs_admin as fs_admin
from app.cloud.data import google_listen, google_write
from app.cloud.data import google_names as n
from app.cloud.data import google_tables_firestore as tables_v1
from app.cloud.data import google_tables_firestore_admin as tables_admin
from app.cloud.data import google_tables_firestore_services as services_table
from app.cloud.data.google_names import Scope
from app.cloud.data.settings_google import load as load_settings
from app.cloud.grpc import calls, messages
from app.config import Settings

log = logging.getLogger("app.cloud")
V1 = "google.firestore.v1"
ADMIN = "google.firestore.admin.v1"
ANY = "google.protobuf.Any"
EMPTY = "google.protobuf.Empty"
OPERATIONS = "google.longrunning.Operations"
# The package whose message tables hold each service's messages.
PACKAGE_OF = {
    "google.firestore.v1.Firestore": V1,
    "google.firestore.admin.v1.FirestoreAdmin": ADMIN,
    OPERATIONS: ADMIN,
}

Run = Callable[[str, Mapping[str, str], dict[str, Any]], Awaitable[Any]]
OpenScope = Callable[[str, Mapping[str, str]], Awaitable[Scope]]
Stream = Callable[[Scope, AsyncIterator[dict[str, Any]]], AsyncIterator[dict[str, Any]]]


@dataclass(frozen=True)
class Ports:
    """What the gRPC calls use: `run` answers one call (a unary or a server stream) from its JSON
    form; `open` signs a stream in; `listen` and `write` are the two streams. `ports` gives the
    real ones; a test gives its own."""

    run: Run
    open: OpenScope
    listen: Stream
    write: Stream


def status_of(refused: Refused) -> grpc.StatusCode:
    """The gRPC status named by the refusal's code (Google's own names), else by its HTTP status."""
    named = grpc.StatusCode.__members__.get(refused.code)
    return named if named is not None else calls.status_of(refused)


@cache
def _classes() -> dict[str, dict[str, type[Message]]]:
    """The message classes of each package, built once, at first use."""
    return {
        V1: messages.build(
            V1, "google/firestore/v1/serve_table.proto", tables_v1.MESSAGES, tables_v1.ENUMS
        ),
        ADMIN: messages.build(
            ADMIN,
            "google/firestore/admin/v1/serve_table.proto",
            tables_admin.MESSAGES,
            tables_admin.ENUMS,
        ),
    }


def _cls(table: Mapping[str, type[Message]], name: str) -> type[Message]:
    return empty_pb2.Empty if name == EMPTY else table[name]


def _methods(service: str) -> list[calls.Method]:
    """The methods of one service, with their message classes, as the table names them."""
    table = _classes()[PACKAGE_OF[service]]
    return [
        calls.Method(
            f"/{service}/{name}",
            _cls(table, request),
            _cls(table, response),
            client_streams=client,
            server_streams=server,
        )
        for name, request, response, client, server in services_table.SERVICES[service]
    ]


def _metadata(context: grpc.aio.ServicerContext) -> dict[str, str]:
    return {
        key.lower(): value
        for key, value in (context.invocation_metadata() or ())
        if isinstance(value, str)
    }


def _request(path: str, headers: Mapping[str, str]) -> Request:
    return Request(
        method="POST",
        raw_path=path,
        query="",
        headers=dict(headers),
        body=b"",
        request_id=str(uuid4()),
    )


def _off() -> None:
    if not load_settings().google_data_enabled:
        raise data_google.OFF


async def _scope(call: Call) -> Scope:
    """The signed-in key's scope. A key with no Firestore prefix is refused, as in the REST door."""
    caller = await auth.google_caller(call, "firestore")
    scope = await data_google.caller_scope(call, caller)
    if scope.firestore_prefix is None:
        raise n.denied("This key has no name prefix for firestore: add it to the key.")
    return scope


def _adapt(method: str, body: dict[str, Any]) -> dict[str, Any]:
    """The REST door puts the name of an update at the top of its request; gRPC carries the name
    inside the message it updates, so it is copied up for the handler."""
    if method == "UpdateDatabase":
        return {**body, "name": (body.get("database") or {}).get("name", "")}
    if method == "UpdateField":
        return {**body, "name": (body.get("field") or {}).get("name", "")}
    if method == "UpdateBackupSchedule":
        return {**body, "name": (body.get("backupSchedule") or {}).get("name", "")}
    return body


async def _call(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    path: str,
    headers: Mapping[str, str],
    body: dict[str, Any],
) -> Any:
    """One call, in one transaction: signed in, checked, then answered. Refusals are raised."""
    method = path.rsplit("/", 1)[1]
    if method in fs_admin.REFUSED:
        # Refused before the sign-in, as the REST door refuses it.
        raise Refused("UNIMPLEMENTED", fs_admin.REFUSED[method], 501)
    _off()
    try:
        async with sessions.begin() as session:
            call = Call(
                _request(path, headers), session, settings, datetime.now(UTC), sessions, None
            )
            scope = await _scope(call)
            return await firestore.unary(call, scope, method, _adapt(method, body))
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        raise data_google.STORE from None
    except Refused:
        raise
    except Exception as error:
        # Only the type is logged: a database error can quote a value.
        log.error("firestore call failed: %s", type(error).__name__)
        raise data_google.INTERNAL from None


async def _open(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    path: str,
    headers: Mapping[str, str],
) -> Scope:
    """The sign-in of a stream, in a transaction of its own; the stream then runs without one."""
    _off()
    async with sessions.begin() as session:
        return await _scope(
            Call(_request(path, headers), session, settings, datetime.now(UTC), sessions, None)
        )


def ports(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> Ports:
    """The real ports: the calls of the database, and the two streams of google_listen and
    google_write, which take the server's sessions."""

    async def run(path: str, headers: Mapping[str, str], body: dict[str, Any]) -> Any:
        return await _call(sessions, settings, path, headers, body)

    async def open_scope(path: str, headers: Mapping[str, str]) -> Scope:
        return await _open(sessions, settings, path, headers)

    def listen(
        scope: Scope, requests: AsyncIterator[dict[str, Any]]
    ) -> AsyncIterator[dict[str, Any]]:
        return google_listen.listen(sessions, settings, scope, requests)

    def write(
        scope: Scope, requests: AsyncIterator[dict[str, Any]]
    ) -> AsyncIterator[dict[str, Any]]:
        return google_write.write(sessions, scope, requests)

    return Ports(run=run, open=open_scope, listen=listen, write=write)


def _packed(value: Any) -> any_pb2.Any:
    """An Any in the JSON form, as the REST door answers an operation's metadata or response, packed
    as binary: the message its type names is built from the admin table. A type that is not in the
    table is a failure of the server, not of the client."""
    url = str(value.get("@type", "")) if isinstance(value, dict) else ""
    short = url.rsplit("/", 1)[-1]
    prefix = ADMIN + "."
    cls = None
    if short.startswith(prefix):
        cls = _classes()[ADMIN].get(short[len(prefix) :].replace(".", "_"))
    if cls is None:
        raise data_google.INTERNAL
    body = {key: item for key, item in value.items() if key != "@type"}
    inner = json_format.ParseDict(body, cls(), ignore_unknown_fields=True)
    return any_pb2.Any(type_url=url, value=inner.SerializeToString())


def packed_of(reply: Mapping[str, Any]) -> dict[str, type[Message]]:
    """The class of each Any field (metadata, response) of an operation's JSON, by the type its
    "@type" names. Nested names are joined with underscores, as the admin table has them."""
    table = _classes()[ADMIN]
    found: dict[str, type[Message]] = {}
    for field in ("metadata", "response"):
        value = reply.get(field)
        short = str(value.get("@type", "")).rsplit("/", 1)[-1] if isinstance(value, Mapping) else ""
        if short.startswith(ADMIN + "."):
            cls = table.get(short[len(ADMIN) + 1 :].replace(".", "_"))
            if cls is not None:
                found[field] = cls
    return found


def _message(reply: Any, cls: type[Message]) -> Message:
    """The response message of one JSON answer. Any fields are packed, the rest is parsed."""
    reply = reply or {}
    anys = [
        field.name
        for field in cls.DESCRIPTOR.fields
        if field.message_type is not None and field.message_type.full_name == ANY
    ]
    plain = {key: item for key, item in reply.items() if key not in anys}
    message = json_format.ParseDict(plain, cls(), ignore_unknown_fields=True)
    for name in anys:
        if reply.get(name) is not None:
            # The Any of the message's own pool is a different class from the one `_packed` makes,
            # so its two fields are copied rather than the object.
            packed = _packed(reply[name])
            target = getattr(message, name)
            target.type_url, target.value = packed.type_url, packed.value
    return message


def _unary(
    method: calls.Method, run: Run
) -> Callable[[Message, grpc.aio.ServicerContext], Awaitable[Message]]:
    async def call(request: Message, context: grpc.aio.ServicerContext) -> Message:
        reply = await _answer(method.path, run, context, request)
        return await _parsed(context, reply, method.response)

    return call


def _server_stream(
    method: calls.Method, run: Run
) -> Callable[[Message, grpc.aio.ServicerContext], AsyncIterator[Message]]:
    async def call(request: Message, context: grpc.aio.ServicerContext) -> AsyncIterator[Message]:
        reply = await _answer(method.path, run, context, request)
        for item in reply if isinstance(reply, list) else [reply]:
            yield await _parsed(context, item, method.response)

    return call


async def _answer(path: str, run: Run, context: grpc.aio.ServicerContext, request: Message) -> Any:
    body = json_format.MessageToDict(request)
    try:
        return await run(path, _metadata(context), body)
    except Refused as refused:
        await context.abort(status_of(refused), refused.message)  # abort never returns


async def _parsed(context: grpc.aio.ServicerContext, reply: Any, cls: type[Message]) -> Message:
    """The response message of one answer, or the call ends with a status when it does not fit."""
    try:
        return _message(reply, cls)
    except Refused as refused:
        await context.abort(status_of(refused), refused.message)
    except json_format.ParseError:
        # An answer that does not fit its message is a failure of the server, not of the client.
        log.error("firestore answer does not fit its message")
        await context.abort(grpc.StatusCode.INTERNAL, data_google.INTERNAL.message)


async def _requests_json(requests: AsyncIterator[Message]) -> AsyncIterator[dict[str, Any]]:
    """The client's messages as JSON objects. A stream with too many messages is refused."""
    count = 0
    async for request in requests:
        count += 1
        if count > calls.MAX_STREAM_MESSAGES:
            raise Refused("RESOURCE_EXHAUSTED", "The stream has too many messages.", 429)
        yield json_format.MessageToDict(request)


def _bidi(
    method: calls.Method, open_scope: OpenScope, stream: Stream
) -> Callable[[AsyncIterator[Message], grpc.aio.ServicerContext], AsyncIterator[Message]]:
    async def call(
        requests: AsyncIterator[Message], context: grpc.aio.ServicerContext
    ) -> AsyncIterator[Message]:
        try:
            scope = await open_scope(method.path, _metadata(context))
            async for answer in stream(scope, _requests_json(requests)):
                yield await _parsed(context, answer, method.response)
        except Refused as refused:
            await context.abort(status_of(refused), refused.message)

    return call


def _handler(method: calls.Method, port: Ports) -> grpc.RpcMethodHandler:
    options = {
        "request_deserializer": method.request.FromString,
        "response_serializer": method.response.SerializeToString,
    }
    name = method.path.rsplit("/", 1)[1]
    if method.client_streams and method.server_streams:
        streams = {"Listen": port.listen, "Write": port.write}
        return grpc.stream_stream_rpc_method_handler(
            _bidi(method, port.open, streams[name]), **options
        )
    if method.server_streams:
        return grpc.unary_stream_rpc_method_handler(_server_stream(method, port.run), **options)
    return grpc.unary_unary_rpc_method_handler(_unary(method, port.run), **options)


def operations_methods() -> list[calls.Method]:
    """The methods of google.longrunning.Operations as Firestore's admin table names them. The
    server takes the operations of every part from operations.py, which comes first in its list."""
    return _methods(OPERATIONS)


def services(port: Ports) -> list[grpc.GenericRpcHandler]:
    """The generic handlers of the two Firestore services, each method answered through `port`. The
    operations are served by operations.py, which serves them for every part."""
    return [
        grpc.method_handlers_generic_handler(
            service,
            {method.path.rsplit("/", 1)[1]: _handler(method, port) for method in _methods(service)},
        )
        for service in services_table.SERVICES
        if service != OPERATIONS
    ]


def grpc_handlers(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> list[Any]:
    """What server.py adds to the gRPC server: the Firestore services with the real ports."""
    return services(ports(sessions, settings))
