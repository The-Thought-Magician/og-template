"""The gRPC calls module in both stream directions: each request is one call of the same invoke,
with the same metadata, so the sign-in is checked each time; a refusal ends the call with the
status of its HTTP code; a stream with too many requests is ended. A message built here, with
an int64 field, stands in for the service messages, so no monitor table is loaded.
No server is started."""

from collections.abc import AsyncIterator, Mapping
from typing import Any, cast

import grpc
import pytest
from google.protobuf.message import Message

from app.cloud.call import Refused
from app.cloud.grpc import calls, messages

TICK = messages.build("pkg.tests", "tick.proto", {"Tick": [("seconds", 1, "int64")]})["Tick"]
BIDI = calls.Method("/pkg.Svc/Echo", TICK, TICK, client_streams=True, server_streams=True)


class _Aborted(Exception):
    pass


class _Context:
    def __init__(self, metadata: list[tuple[str, str]]) -> None:
        self.metadata = metadata
        self.aborted: tuple[grpc.StatusCode, str] | None = None

    def invocation_metadata(self) -> list[tuple[str, str]]:
        return self.metadata

    async def abort(self, code: grpc.StatusCode, details: str) -> None:
        self.aborted = (code, details)
        raise _Aborted()


def _as(context: _Context) -> grpc.aio.ServicerContext:
    return cast(grpc.aio.ServicerContext, context)


async def _requests(*items: Message) -> AsyncIterator[Message]:
    for item in items:
        yield item


def _plus_one(seen: list[tuple[str, Mapping[str, str], dict[str, Any]]]) -> Any:
    async def invoke(
        path: str, metadata: Mapping[str, str], body: dict[str, Any]
    ) -> dict[str, Any]:
        seen.append((path, metadata, body))
        return {"seconds": str(int(body["seconds"]) + 1)}

    return invoke


def test_each_kind_of_method_gets_its_grpc_handler() -> None:
    handlers = {
        (False, False): calls._handler(calls.Method("/p.S/A", TICK, TICK), _plus_one([])),
        (False, True): calls._handler(
            calls.Method("/p.S/B", TICK, TICK, server_streams=True), _plus_one([])
        ),
        (True, False): calls._handler(
            calls.Method("/p.S/C", TICK, TICK, client_streams=True), _plus_one([])
        ),
        (True, True): calls._handler(BIDI, _plus_one([])),
    }
    for (client, server), handler in handlers.items():
        assert handler.request_streaming is client
        assert handler.response_streaming is server


async def test_a_bidi_stream_answers_each_request_with_the_same_sign_in() -> None:
    seen: list[tuple[str, Mapping[str, str], dict[str, Any]]] = []
    context = _Context([("Authorization", "Bearer t")])
    replies = calls._bidi(BIDI, _plus_one(seen))(
        _requests(TICK(seconds=1), TICK(seconds=2)), _as(context)
    )
    assert [reply.seconds async for reply in replies] == [2, 3]
    assert [entry[1] for entry in seen] == [{"authorization": "Bearer t"}] * 2
    assert {entry[0] for entry in seen} == {"/pkg.Svc/Echo"}


async def test_a_refusal_ends_the_stream_with_its_status() -> None:
    async def invoke(
        path: str, metadata: Mapping[str, str], body: dict[str, Any]
    ) -> dict[str, Any]:
        raise Refused("PERMISSION_DENIED", "no", 403)

    context = _Context([])
    with pytest.raises(_Aborted):
        [
            reply
            async for reply in calls._bidi(BIDI, invoke)(_requests(TICK(seconds=1)), _as(context))
        ]
    assert context.aborted == (grpc.StatusCode.PERMISSION_DENIED, "no")


async def test_a_stream_with_too_many_requests_is_ended(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(calls, "MAX_STREAM_MESSAGES", 1)
    context = _Context([])
    with pytest.raises(_Aborted):
        [
            reply
            async for reply in calls._bidi(BIDI, _plus_one([]))(
                _requests(TICK(seconds=1), TICK(seconds=2)), _as(context)
            )
        ]
    assert context.aborted is not None
    assert context.aborted[0] is grpc.StatusCode.RESOURCE_EXHAUSTED


async def test_a_client_stream_answers_with_the_reply_to_its_last_request() -> None:
    method = calls.Method("/pkg.Svc/Collect", TICK, TICK, client_streams=True)
    reply = await calls._client_stream(method, _plus_one([]))(
        _requests(TICK(seconds=1), TICK(seconds=5)), _as(_Context([]))
    )
    assert reply.seconds == 6


async def test_a_server_stream_sends_the_one_reply_and_ends() -> None:
    method = calls.Method("/pkg.Svc/Tail", TICK, TICK, server_streams=True)
    replies = calls._server_stream(method, _plus_one([]))(TICK(seconds=5), _as(_Context([])))
    assert [reply.seconds async for reply in replies] == [6]
