"""gRPC methods answered by the same code as the JSON door.

A call comes in as a message. It is turned into the JSON object the door would get (field names in
lower camel case, as Google's JSON has them, int64 as strings), it goes to `invoke`, which is the
monitor's `call_json`, and the object it returns is turned back into the response message. So each
operation is written once, in the part that answers the JSON door. A refusal comes back as the gRPC
status that matches its HTTP status.

Streams follow the same rules, message by message. Each request message is one call of `invoke`,
with the same metadata, so the sign-in is checked for each one; each reply is one response message.
A client stream answers with the reply to its last request. A server stream has one request and
sends its one reply, as the door does. A bidirectional stream answers each request as it comes, and
ends when the client ends its requests. A stream may carry at most MAX_STREAM_MESSAGES requests.
"""

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import grpc
from google.protobuf import json_format
from google.protobuf.message import Message

from app.cloud.call import Refused

# What invoke gets: the gRPC path, the metadata (lower-case names, so the bearer token is in
# "authorization"), and the request as a JSON object. It returns the response as a JSON object.
Invoke = Callable[[str, Mapping[str, str], dict[str, Any]], Awaitable[dict[str, Any]]]
# Requests one stream may carry. A longer stream is ended with RESOURCE_EXHAUSTED.
MAX_STREAM_MESSAGES = 1000

STATUSES = {
    400: grpc.StatusCode.INVALID_ARGUMENT,
    401: grpc.StatusCode.UNAUTHENTICATED,
    403: grpc.StatusCode.PERMISSION_DENIED,
    404: grpc.StatusCode.NOT_FOUND,
    409: grpc.StatusCode.ALREADY_EXISTS,
    413: grpc.StatusCode.INVALID_ARGUMENT,
    429: grpc.StatusCode.RESOURCE_EXHAUSTED,
    500: grpc.StatusCode.INTERNAL,
    501: grpc.StatusCode.UNIMPLEMENTED,
    503: grpc.StatusCode.UNAVAILABLE,
}


@dataclass(frozen=True)
class Method:
    """One method: its full path, as gRPC names it, its two message classes, and whether the
    client (`client_streams`) or the server (`server_streams`) sends or gets a stream."""

    path: str
    request: type[Message]
    response: type[Message]
    client_streams: bool = False
    server_streams: bool = False


def status_of(refused: Refused) -> grpc.StatusCode:
    """The gRPC status named by the refusal's code (Google's own names), else by its HTTP status."""
    named = grpc.StatusCode.__members__.get(refused.code)
    return named if named is not None else STATUSES.get(refused.status, grpc.StatusCode.UNKNOWN)


async def _once(
    method: Method, invoke: Invoke, context: grpc.aio.ServicerContext, request: Message
) -> Message:
    """One request message as one call of `invoke`, with this call's or stream's metadata."""
    metadata = {
        key.lower(): value
        for key, value in (context.invocation_metadata() or ())
        if isinstance(value, str)
    }
    body = json_format.MessageToDict(request)
    try:
        reply = await invoke(method.path, metadata, body)
    except Refused as refused:
        # abort never returns: it ends the call by raising.
        await context.abort(status_of(refused), refused.message)
    return json_format.ParseDict(reply, method.response(), ignore_unknown_fields=True)


async def _too_many(context: grpc.aio.ServicerContext, count: int) -> None:
    """Ends the stream when it carries more requests than one stream may. abort never returns."""
    if count > MAX_STREAM_MESSAGES:
        await context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "The stream has too many messages.")


def _unary(
    method: Method, invoke: Invoke
) -> Callable[[Any, grpc.aio.ServicerContext], Awaitable[Any]]:
    async def call(request: Message, context: grpc.aio.ServicerContext) -> Message:
        return await _once(method, invoke, context, request)

    return call


def _server_stream(
    method: Method, invoke: Invoke
) -> Callable[[Any, grpc.aio.ServicerContext], AsyncIterator[Any]]:
    async def call(request: Message, context: grpc.aio.ServicerContext) -> AsyncIterator[Message]:
        yield await _once(method, invoke, context, request)

    return call


def _client_stream(
    method: Method, invoke: Invoke
) -> Callable[[AsyncIterator[Any], grpc.aio.ServicerContext], Awaitable[Any]]:
    async def call(requests: AsyncIterator[Any], context: grpc.aio.ServicerContext) -> Message:
        reply: Message = method.response()
        count = 0
        async for request in requests:
            count += 1
            await _too_many(context, count)
            reply = await _once(method, invoke, context, request)
        return reply

    return call


def _bidi(
    method: Method, invoke: Invoke
) -> Callable[[AsyncIterator[Any], grpc.aio.ServicerContext], AsyncIterator[Any]]:
    async def call(
        requests: AsyncIterator[Any], context: grpc.aio.ServicerContext
    ) -> AsyncIterator[Message]:
        count = 0
        async for request in requests:
            count += 1
            await _too_many(context, count)
            yield await _once(method, invoke, context, request)

    return call


def _handler(method: Method, invoke: Invoke) -> grpc.RpcMethodHandler:
    """The gRPC handler of one method, of the kind its two stream flags name."""
    options = {
        "request_deserializer": method.request.FromString,
        "response_serializer": method.response.SerializeToString,
    }
    if method.client_streams and method.server_streams:
        return grpc.stream_stream_rpc_method_handler(_bidi(method, invoke), **options)
    if method.client_streams:
        return grpc.stream_unary_rpc_method_handler(_client_stream(method, invoke), **options)
    if method.server_streams:
        return grpc.unary_stream_rpc_method_handler(_server_stream(method, invoke), **options)
    return grpc.unary_unary_rpc_method_handler(_unary(method, invoke), **options)


def service(name: str, methods: Sequence[Method], invoke: Invoke) -> grpc.GenericRpcHandler:
    """The handler of one service, such as google.monitoring.v3.MetricService, with its methods
    named by their short names (for example CreateTimeSeries)."""
    handlers = {method.path.rsplit("/", 1)[1]: _handler(method, invoke) for method in methods}
    return grpc.method_handlers_generic_handler(name, handlers)
