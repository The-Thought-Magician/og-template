"""The one google.longrunning.Operations service over a real local channel: a claimed operation is
answered by the first part that claims it, a refusal reaches the caller with its status, a name no
part claims is NOT_FOUND, and WaitOperation is UNIMPLEMENTED. The parts' claims and forms are
checked on their own, with the parts' own `matches`. The parts' owners are stubs here, so no
database, sign-in or network is needed."""

from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any, cast

import grpc
import pytest

from app.cloud.call import Refused
from app.cloud.grpc import firestore, operations

RUN_OP = "projects/p/locations/l/operations/run-" + "a" * 32
NET_OP = "projects/p/locations/l/operations/net-gateway"
FS_OP = "projects/p/databases/(default)/operations/op1"
METHODS = {method.path.rsplit("/", 1)[1]: method for method in firestore.operations_methods()}
PATH = "/google.longrunning.Operations/{}"


def _stub(
    claims: Callable[[str, Mapping[str, Any]], bool], reply: dict[str, Any] | Refused
) -> tuple[Any, Any, Any]:
    """An owner that claims the calls `claims` names, and answers `reply` or refuses with it."""

    async def invoke(
        path: str, metadata: Mapping[str, str], body: dict[str, Any]
    ) -> dict[str, Any]:
        del path, metadata, body
        if isinstance(reply, Refused):
            raise reply
        return reply

    return claims, invoke, _no_any


def _no_any(reply: Mapping[str, Any]) -> dict[str, Any]:
    del reply
    return {}


def _names(name: str) -> Callable[[str, Mapping[str, Any]], bool]:
    return lambda path, body: body.get("name") == name


@pytest.fixture
async def served(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Callable[[list[Any]], Any]]:
    """A server that answers with the owners the test gives; yields a channel maker."""
    servers: list[grpc.aio.Server] = []
    channels: list[grpc.aio.Channel] = []

    async def start(owners: list[Any]) -> grpc.aio.Channel:
        monkeypatch.setattr(operations, "_owners", lambda sessions, settings: owners)
        server = grpc.aio.server()
        server.add_generic_rpc_handlers(
            tuple(operations.grpc_handlers(cast(Any, None), cast(Any, None)))
        )
        port = server.add_insecure_port("127.0.0.1:0")
        await server.start()
        servers.append(server)
        channel = grpc.aio.insecure_channel(f"127.0.0.1:{port}")
        channels.append(channel)
        return channel

    yield start
    for channel in channels:
        await channel.close()
    for server in servers:
        await server.stop(None)


def _get(channel: grpc.aio.Channel) -> Any:
    method = METHODS["GetOperation"]
    return channel.unary_unary(
        PATH.format("GetOperation"),
        request_serializer=method.request.SerializeToString,
        response_deserializer=method.response.FromString,
    )


async def test_a_claimed_operation_is_answered_over_the_channel(served: Any) -> None:
    channel = await served([_stub(_names(NET_OP), {"name": NET_OP, "done": True})])
    answer = await _get(channel)(METHODS["GetOperation"].request(name=NET_OP))
    assert answer.name == NET_OP
    assert answer.done is True


async def test_a_name_no_part_claims_is_not_found_over_the_channel(served: Any) -> None:
    channel = await served([_stub(_names(RUN_OP), {"name": RUN_OP})])
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        await _get(channel)(METHODS["GetOperation"].request(name=NET_OP))
    assert raised.value.code() == grpc.StatusCode.NOT_FOUND


async def test_a_refusal_of_the_claiming_part_reaches_the_caller_with_its_status(
    served: Any,
) -> None:
    refused = Refused("PERMISSION_DENIED", "This key has no name for apigateway.", 403)
    channel = await served([_stub(_names(NET_OP), refused)])
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        await _get(channel)(METHODS["GetOperation"].request(name=NET_OP))
    assert raised.value.code() == grpc.StatusCode.PERMISSION_DENIED
    assert raised.value.details() == "This key has no name for apigateway."


async def test_a_later_part_answers_when_the_first_one_refuses(served: Any) -> None:
    refused = Refused("PERMISSION_DENIED", "No.", 403)
    channel = await served(
        [
            _stub(_names(RUN_OP), refused),
            _stub(_names(RUN_OP), {"name": RUN_OP, "done": False}),
        ]
    )
    answer = await _get(channel)(METHODS["GetOperation"].request(name=RUN_OP))
    assert answer.name == RUN_OP


async def test_the_first_refusal_that_is_not_not_found_is_the_one_reported(served: Any) -> None:
    denied = Refused("PERMISSION_DENIED", "No.", 403)
    missing = Refused("NOT_FOUND", "Missing.", 404)
    cases = [
        ([_stub(_names(RUN_OP), denied), _stub(_names(RUN_OP), missing)], "PERMISSION_DENIED"),
        ([_stub(_names(RUN_OP), missing), _stub(_names(RUN_OP), denied)], "PERMISSION_DENIED"),
        ([_stub(_names(RUN_OP), missing), _stub(_names(RUN_OP), missing)], "NOT_FOUND"),
    ]
    for owners, expected in cases:
        channel = await served(owners)
        with pytest.raises(grpc.aio.AioRpcError) as raised:
            await _get(channel)(METHODS["GetOperation"].request(name=RUN_OP))
        assert raised.value.code().name == expected


async def test_wait_operation_is_unimplemented_before_any_part_is_asked(served: Any) -> None:
    asked: list[str] = []

    def claims(path: str, body: Mapping[str, Any]) -> bool:
        asked.append(path)
        return True

    channel = await served([_stub(claims, {})])
    method = METHODS["WaitOperation"]
    wait = channel.unary_unary(
        PATH.format("WaitOperation"),
        request_serializer=method.request.SerializeToString,
        response_deserializer=method.response.FromString,
    )
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        await wait(method.request(name=RUN_OP))
    assert raised.value.code() == grpc.StatusCode.UNIMPLEMENTED
    assert asked == []


def test_each_operations_method_of_a_rest_part_is_its_rest_call() -> None:
    form = operations._form("v2")
    assert form(PATH.format("GetOperation"), {"name": RUN_OP}) == (
        "GET",
        f"/v2/{RUN_OP}",
        "",
        {},
    )
    assert form(PATH.format("DeleteOperation"), {"name": RUN_OP}) == (
        "DELETE",
        f"/v2/{RUN_OP}",
        "",
        {},
    )
    assert form(PATH.format("CancelOperation"), {"name": RUN_OP}) == (
        "POST",
        f"/v2/{RUN_OP}:cancel",
        "",
        {},
    )
    listed = form(
        PATH.format("ListOperations"),
        {"name": "projects/p/locations/l", "pageSize": 5, "filter": "", "pageToken": "t"},
    )
    assert listed == (
        "GET",
        "/v2/projects/p/locations/l/operations",
        "pageSize=5&pageToken=t",
        {},
    )


def test_firestore_claims_its_operations_and_its_database_lists() -> None:
    assert operations._claim_firestore(PATH.format("GetOperation"), {"name": FS_OP})
    assert operations._claim_firestore(
        PATH.format("ListOperations"), {"name": "projects/p/databases/(default)"}
    )
    assert not operations._claim_firestore(PATH.format("GetOperation"), {"name": RUN_OP})


def test_each_part_claims_the_operations_its_rest_door_would_answer() -> None:
    run_form = operations._form("v2")
    run_claim = operations._claim_part(run_form, operations.google_containers.matches, "run")
    assert run_claim(PATH.format("GetOperation"), {"name": RUN_OP})
    assert run_claim(PATH.format("ListOperations"), {"name": "projects/p/locations/l"})
    assert not run_claim(PATH.format("GetOperation"), {"name": FS_OP})
    net_form = operations._form("v1")
    net_claim = operations._claim_part(net_form, operations.network.matches, "apigateway")
    assert net_claim(PATH.format("GetOperation"), {"name": NET_OP})
    assert not net_claim(PATH.format("GetOperation"), {"name": FS_OP})


def test_the_parts_are_asked_in_order_firestore_network_functions_build_then_cloud_run() -> None:
    owners = operations._owners(cast(Any, None), cast(Any, None))
    assert len(owners) == 5
    assert owners[0][0] is operations._claim_firestore
    assert owners[1][0](PATH.format("GetOperation"), {"name": NET_OP})
    assert owners[4][0](PATH.format("GetOperation"), {"name": RUN_OP})


async def test_an_operation_metadata_is_packed_as_the_type_its_part_names(served: Any) -> None:
    """The Any field keeps the type its part's JSON names, so a client can unpack it."""
    metadata_type = "type.googleapis.com/google.firestore.admin.v1.IndexOperationMetadata"
    reply = {"name": FS_OP, "done": True, "metadata": {"@type": metadata_type}}

    async def invoke(
        path: str, metadata: Mapping[str, str], body: dict[str, Any]
    ) -> dict[str, Any]:
        del path, metadata, body
        return reply

    channel = await served([(_names(FS_OP), invoke, firestore.packed_of)])
    answer = await _get(channel)(METHODS["GetOperation"].request(name=FS_OP))
    assert answer.metadata.type_url == metadata_type
    assert answer.metadata.Unpack(firestore.packed_of(reply)["metadata"]())


async def test_an_operation_metadata_of_an_unknown_type_is_left_empty(served: Any) -> None:
    """A type the admin table lacks is not guessed: the Any field stays empty."""
    reply = {
        "name": FS_OP,
        "done": True,
        "metadata": {"@type": "type.googleapis.com/google.firestore.admin.v1.NoSuchType"},
    }

    async def invoke(
        path: str, metadata: Mapping[str, str], body: dict[str, Any]
    ) -> dict[str, Any]:
        del path, metadata, body
        return reply

    channel = await served([(_names(FS_OP), invoke, firestore.packed_of)])
    answer = await _get(channel)(METHODS["GetOperation"].request(name=FS_OP))
    assert answer.metadata.type_url == ""
