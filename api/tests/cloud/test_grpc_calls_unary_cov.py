"""A unary method served by calls.service over a real local channel: the request becomes the JSON
object the invoke gets, with the call's metadata, and the object it returns becomes the reply; a
refusal ends the call with the status named by its code. No database and no monitor table: the
messages are built here."""

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import Any

import grpc
import pytest

from app.cloud.call import Refused
from app.cloud.grpc import calls, messages

TICK = messages.build("pkg.unary", "unary.proto", {"Tick": [("seconds", 1, "int64")]})["Tick"]
ONCE = calls.Method("/pkg.Unary/Once", TICK, TICK)


@dataclass
class _Stub:
    seen: list[tuple[str, dict[str, str], dict[str, Any]]] = field(default_factory=list)
    refusal: Refused | None = None


@pytest.fixture
async def served() -> AsyncIterator[tuple[_Stub, grpc.aio.Channel]]:
    stub = _Stub()

    async def invoke(
        path: str, metadata: Mapping[str, str], body: dict[str, Any]
    ) -> dict[str, Any]:
        stub.seen.append((path, dict(metadata), body))
        if stub.refusal is not None:
            raise stub.refusal
        return {"seconds": str(int(body["seconds"]) + 1)}

    server = grpc.aio.server()
    server.add_generic_rpc_handlers((calls.service("pkg.Unary", [ONCE], invoke),))
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    channel = grpc.aio.insecure_channel(f"127.0.0.1:{port}")
    yield stub, channel
    await channel.close()
    await server.stop(None)


def _once(channel: grpc.aio.Channel) -> Any:
    return channel.unary_unary(
        ONCE.path,
        request_serializer=TICK.SerializeToString,
        response_deserializer=TICK.FromString,
    )


async def test_a_unary_call_is_answered_with_the_invoke_reply_and_its_metadata(
    served: tuple[_Stub, grpc.aio.Channel],
) -> None:
    stub, channel = served
    reply = await _once(channel)(TICK(seconds=4), metadata=(("authorization", "Bearer t"),))
    assert reply.seconds == 5
    (path, metadata, body) = stub.seen[0]
    assert (path, body) == (ONCE.path, {"seconds": "4"})
    assert metadata["authorization"] == "Bearer t"


async def test_a_refusal_of_a_unary_call_ends_it_with_the_status_of_its_code(
    served: tuple[_Stub, grpc.aio.Channel],
) -> None:
    stub, channel = served
    stub.refusal = Refused("PERMISSION_DENIED", "This key has no name for it.", 403)
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        await _once(channel)(TICK(seconds=1), metadata=(("authorization", "Bearer t"),))
    assert raised.value.code() == grpc.StatusCode.PERMISSION_DENIED
    assert raised.value.details() == "This key has no name for it."
