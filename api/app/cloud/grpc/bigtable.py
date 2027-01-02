"""Bigtable over gRPC: google.bigtable.v2.Bigtable, google.bigtable.admin.v2 (the table and the
instance admins) and google.iam.v1.IAMPolicy, answered by the same handlers as the REST door.

The services and their methods come from google_tables_bigtable_services.py, and the messages from
the Bigtable message tables, built once at first use. A call's message becomes the JSON object the
handlers read (json_format's canonical names, int64 as strings, bytes as base64), and the handler's
answer becomes the response message. Each call signs in with its own metadata, in its own
transaction, and checks the key's Bigtable name prefix, as the REST door does. A refusal ends the
call with the gRPC status named by its code, or else by its HTTP status.

ReadRows, SampleRowKeys, MutateRows, ExecuteQuery, ReadChangeStream and
GenerateInitialChangeStreamPartitions are server streams: the answer is a list, and each item is
sent as one message. The session calls (OpenTable, OpenAuthorizedView, OpenMaterializedView, which
are bidirectional) and GetClientConfiguration are refused with a sentence, before any sign-in.
The Longrunning Operations service is not served here: it is served by the Firestore door, and
Bigtable's admin calls answer with operations that are already done, so nothing polls them.
"""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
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
from app.cloud.data import google_bigtable
from app.cloud.data import google_names as n
from app.cloud.data import google_tables_bigtable as tables_v2
from app.cloud.data import google_tables_bigtable_admin as tables_admin
from app.cloud.data import google_tables_bigtable_admin_api as tables_api
from app.cloud.data import google_tables_bigtable_services as services_table
from app.cloud.data import google_tables_bigtable_session as tables_session
from app.cloud.data.google_names import Scope
from app.cloud.data.settings_google import load as load_settings
from app.cloud.grpc import calls, messages
from app.config import Settings

log = logging.getLogger("app.cloud")
V2 = "google.bigtable.v2"
ADMIN = "google.bigtable.admin.v2"
ANY = "google.protobuf.Any"
EMPTY = "google.protobuf.Empty"
# The sign-in audience of each service, as the REST door names it.
AUDIENCE = {
    "google.bigtable.v2.Bigtable": "bigtable",
    "google.bigtable.admin.v2.BigtableTableAdmin": "bigtableadmin",
    "google.bigtable.admin.v2.BigtableInstanceAdmin": "bigtableadmin",
    "google.iam.v1.IAMPolicy": "bigtableadmin",
}
# The package whose message tables hold each service's messages.
PACKAGE_OF = {
    "google.bigtable.v2.Bigtable": V2,
    "google.bigtable.admin.v2.BigtableTableAdmin": ADMIN,
    "google.bigtable.admin.v2.BigtableInstanceAdmin": ADMIN,
    "google.iam.v1.IAMPolicy": ADMIN,
}
# Calls this server does not build, with the sentence the client gets.
NOT_BUILT = {
    "OpenTable": "Bigtable sessions are not built on this server.",
    "OpenAuthorizedView": "Bigtable sessions are not built on this server.",
    "OpenMaterializedView": "Bigtable sessions are not built on this server.",
    "GetClientConfiguration": "The Bigtable client configuration call is not built on this server.",
}

Run = Callable[[str, Mapping[str, str], dict[str, Any]], Awaitable[Any]]


def status_of(refused: Refused) -> grpc.StatusCode:
    """The gRPC status named by the refusal's code (Google's own names), else by its HTTP status."""
    named = grpc.StatusCode.__members__.get(refused.code)
    return named if named is not None else calls.status_of(refused)


@cache
def _classes() -> dict[str, dict[str, type[Message]]]:
    """The message classes of each package, built once, at first use. The session tables and the
    IAM and Google copies are merged in, so every name a table uses is in the same dictionary."""
    return {
        V2: messages.build(
            V2,
            "google/bigtable/v2/serve_table.proto",
            {**tables_v2.MESSAGES, **tables_session.MESSAGES},
            {**tables_v2.ENUMS, **tables_session.ENUMS},
        ),
        ADMIN: messages.build(
            ADMIN,
            "google/bigtable/admin/v2/serve_table.proto",
            {**tables_admin.MESSAGES, **tables_api.MESSAGES},
            {**tables_admin.ENUMS, **tables_api.ENUMS},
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


async def _scope(call: Call, service: str) -> Scope:
    """The signed-in key's scope. A key with no Bigtable prefix is refused, as in the REST door."""
    caller = await auth.google_caller(call, service)
    scope = await data_google.caller_scope(call, caller)
    if scope.bigtable_prefix is None:
        raise n.denied(f"This key has no name prefix for {service}: add it to the key.")
    return scope


async def _call(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    path: str,
    headers: Mapping[str, str],
    body: dict[str, Any],
) -> Any:
    """One call, in one transaction: signed in, checked, then answered. Refusals are raised."""
    method = path.rsplit("/", 1)[1]
    service = AUDIENCE[path.rsplit("/", 1)[0][1:]]
    _off()
    try:
        async with sessions.begin() as session:
            call = Call(
                _request(path, headers), session, settings, datetime.now(UTC), sessions, None
            )
            scope = await _scope(call, service)
            return await google_bigtable.unary(call, scope, method, body)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        raise data_google.STORE from None
    except Refused:
        raise
    except Exception as error:
        # Only the type is logged: a database error can quote a value.
        log.error("bigtable call failed: %s", type(error).__name__)
        raise data_google.INTERNAL from None


def ports(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> Run:
    """The real port: each call runs in its own transaction on the server's sessions."""

    async def run(path: str, headers: Mapping[str, str], body: dict[str, Any]) -> Any:
        return await _call(sessions, settings, path, headers, body)

    return run


def _packed(value: Any) -> any_pb2.Any:
    """An Any in the JSON form, packed as binary. Its type must be a message of the admin tables;
    any other type is a failure of the server, not of the client."""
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


def _message(reply: Any, cls: type[Message]) -> Message:
    """The response message of one JSON answer. Any fields are packed, the rest is parsed. The
    names are the JSON names, as the answer has them."""
    reply = reply or {}
    anys = [
        field
        for field in cls.DESCRIPTOR.fields
        if field.message_type is not None and field.message_type.full_name == ANY
    ]
    plain = {key: item for key, item in reply.items() if key not in {f.json_name for f in anys}}
    message = json_format.ParseDict(plain, cls(), ignore_unknown_fields=True)
    for field in anys:
        if reply.get(field.json_name) is not None:
            # The Any of the message's own pool is a different class from the one `_packed` makes,
            # so its two fields are copied rather than the object.
            packed = _packed(reply[field.json_name])
            target = getattr(message, field.name)
            target.type_url, target.value = packed.type_url, packed.value
    return message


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
        log.error("bigtable answer does not fit its message")
        await context.abort(grpc.StatusCode.INTERNAL, data_google.INTERNAL.message)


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


def _refusing(method: calls.Method, sentence: str) -> grpc.RpcMethodHandler:
    """The handler of a call this server does not build: it ends the call with UNIMPLEMENTED and
    the sentence, and nothing is signed in or run."""
    options = {
        "request_deserializer": method.request.FromString,
        "response_serializer": method.response.SerializeToString,
    }

    async def refuse_stream(
        requests: AsyncIterator[Message], context: grpc.aio.ServicerContext
    ) -> None:
        await context.abort(grpc.StatusCode.UNIMPLEMENTED, sentence)

    async def refuse(request: Message, context: grpc.aio.ServicerContext) -> Message:
        await context.abort(grpc.StatusCode.UNIMPLEMENTED, sentence)

    if method.client_streams:
        return grpc.stream_stream_rpc_method_handler(refuse_stream, **options)
    return grpc.unary_unary_rpc_method_handler(refuse, **options)


def _handler(method: calls.Method, run: Run) -> grpc.RpcMethodHandler:
    name = method.path.rsplit("/", 1)[1]
    if name in NOT_BUILT:
        return _refusing(method, NOT_BUILT[name])
    if method.client_streams:
        raise ValueError(f"{name} streams from the client, and no such call is built")
    options = {
        "request_deserializer": method.request.FromString,
        "response_serializer": method.response.SerializeToString,
    }
    if method.server_streams:
        return grpc.unary_stream_rpc_method_handler(_server_stream(method, run), **options)
    return grpc.unary_unary_rpc_method_handler(_unary(method, run), **options)


def services(run: Run) -> list[grpc.GenericRpcHandler]:
    """The generic handlers of the four services, each method answered through `run`."""
    return [
        grpc.method_handlers_generic_handler(
            service,
            {method.path.rsplit("/", 1)[1]: _handler(method, run) for method in _methods(service)},
        )
        for service in services_table.SERVICES
    ]


def grpc_handlers(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> list[Any]:
    """What server.py adds to the gRPC server: the Bigtable services with the real port."""
    return services(ports(sessions, settings))
