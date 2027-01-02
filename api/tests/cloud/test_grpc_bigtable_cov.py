"""The real port of the Bigtable gRPC server (app/cloud/grpc/bigtable.py `ports`), and the handler
of a client stream that is not built: with the Google data switch off a call is refused before any
work; with the switch on and no sign-in it is refused 401; and a method that streams from the client
and is not one of the refused ones cannot be served, so the table is refused when the handler is
made."""

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any, cast

import grpc
import pytest

from app.cloud.call import Refused
from app.cloud.data import google as data_google
from app.cloud.data import google_tables_bigtable_services as services_table
from app.cloud.grpc import bigtable as bt
from app.cloud.grpc import calls

V2 = bt._classes()[bt.V2]
READ_ROWS = "/google.bigtable.v2.Bigtable/ReadRows"


class _Begin:
    async def __aenter__(self) -> "_Begin":
        return self

    async def __aexit__(self, *_: object) -> None:
        return None


class FakeSessions:
    """Stands in for the server's session maker: a begin() with no database under it."""

    def begin(self) -> _Begin:
        return _Begin()


def _port(monkeypatch: Any, google_data_enabled: bool) -> bt.Run:
    monkeypatch.setattr(
        bt, "load_settings", lambda: SimpleNamespace(google_data_enabled=google_data_enabled)
    )
    return bt.ports(cast(Any, FakeSessions()), cast(Any, SimpleNamespace()))


async def test_the_real_port_refuses_a_call_while_the_service_is_off(monkeypatch: Any) -> None:
    run = _port(monkeypatch, google_data_enabled=False)
    with pytest.raises(Refused) as raised:
        await run(READ_ROWS, {}, {})
    assert raised.value is data_google.OFF


async def test_the_real_port_refuses_a_call_with_no_sign_in(monkeypatch: Any) -> None:
    run = _port(monkeypatch, google_data_enabled=True)
    with pytest.raises(Refused) as raised:
        await run(READ_ROWS, {}, {})
    assert raised.value.status == 401


def test_a_method_that_streams_from_the_client_and_is_not_refused_is_not_built() -> None:
    method = calls.Method(
        "/google.bigtable.v2.Bigtable/Unbuilt",
        V2["ReadRowsRequest"],
        V2["ReadRowsResponse"],
        client_streams=True,
    )

    async def run(path: str, headers: Any, body: dict[str, Any]) -> Any:
        return {}

    with pytest.raises(ValueError, match="Unbuilt streams from the client"):
        bt._handler(method, run)


def test_the_grpc_handlers_are_one_per_service_of_the_table(monkeypatch: Any) -> None:
    monkeypatch.setattr(bt, "load_settings", lambda: SimpleNamespace(google_data_enabled=False))
    handlers = bt.grpc_handlers(cast(Any, FakeSessions()), cast(Any, SimpleNamespace()))
    assert len(handlers) == len(services_table.SERVICES)


class _Answering:
    """A port whose one answer is set by the test."""

    def __init__(self, reply: Any) -> None:
        self.reply = reply

    async def run(self, path: str, headers: Mapping[str, str], body: dict[str, Any]) -> Any:
        return self.reply


async def _create_instance(reply: Any) -> Any:
    """Serves one CreateInstance call whose answer is `reply`, and makes that call."""
    server = grpc.aio.server()
    server.add_generic_rpc_handlers(tuple(bt.services(_Answering(reply).run)))
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    try:
        async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
            create = channel.unary_unary(
                "/google.bigtable.admin.v2.BigtableInstanceAdmin/CreateInstance",
                request_serializer=bt._classes()[bt.ADMIN][
                    "CreateInstanceRequest"
                ].SerializeToString,
                response_deserializer=bt._classes()[bt.ADMIN]["Longrunning_Operation"].FromString,
            )
            request = bt._classes()[bt.ADMIN]["CreateInstanceRequest"](
                parent="projects/p", instance_id="i"
            )
            await create(request, metadata=(("authorization", "Bearer token"),))
    finally:
        await server.stop(None)


async def test_an_unknown_any_in_an_answer_ends_the_call_as_internal() -> None:
    reply = {
        "name": "projects/p/operations/op",
        "done": True,
        "response": {"@type": "type.googleapis.com/google.bigtable.admin.v2.NoSuchMessage"},
    }
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        await _create_instance(reply)
    assert raised.value.code() == grpc.StatusCode.INTERNAL
    assert raised.value.details() == data_google.INTERNAL.message
