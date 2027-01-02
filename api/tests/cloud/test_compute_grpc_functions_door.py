"""Cloud Functions over real gRPC, on a local channel: each method answers as the REST door does,
operations pack their resource, and a refusal has the gRPC status of the REST refusal.

The sign-in is replaced by a key with a prefix (one test uses the real one), and the build runner
only queues, so nothing runs."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import grpc
import pytest
from fastapi import FastAPI
from google.protobuf import any_pb2, empty_pb2

from app.cloud.call import Refused
from app.cloud.compute import google_functions_store as store
from app.cloud.compute import grpc_google_functions as served
from app.cloud.grpc import calls, rest
from app.config import Settings

from .test_compute_google_calls import TOKEN_PATH, as_key, on, send  # noqa: F401 (fixture)

REVEAL = (("authorization", "Bearer x"),)


@dataclass
class Door:
    channel: grpc.aio.Channel
    app: FastAPI
    settings: Settings

    @property
    def parent(self) -> str:
        return f"projects/p/locations/{self.settings.cloud_region}"

    async def call(
        self, method: str, fields: dict[str, Any], metadata: tuple[tuple[str, str], ...] = REVEAL
    ) -> Any:
        table = served.classes()
        request, response = next(
            (q, r) for name, q, r in served.SERVICES[served.SERVICE][1] if name == method
        )
        answer = table["Operation" if response == served.LRO else response]
        sent = self.channel.unary_unary(
            f"/{served.SERVICE}/{method}",
            request_serializer=table[request].SerializeToString,
            response_deserializer=answer.FromString,
        )
        return await sent(table[request](**fields), metadata=metadata)

    async def refused(
        self, method: str, fields: dict[str, Any], metadata: tuple[tuple[str, str], ...] = REVEAL
    ) -> tuple[grpc.StatusCode, str]:
        with pytest.raises(grpc.aio.AioRpcError) as failed:
            await self.call(method, fields, metadata)
        return failed.value.code(), failed.value.details() or ""

    async def as_rest(
        self, verb: str, path: str, query: str = "", body: bytes = b""
    ) -> tuple[grpc.StatusCode, str]:
        """What the REST door refuses this call with, in gRPC's words."""
        with pytest.raises(Refused) as failed:
            await send(self.app, self.settings, verb, f"/v2/{path}", query, body)
        return calls.status_of(failed.value), failed.value.message

    async def source(self) -> str:
        made = await self.call("GenerateUploadUrl", {"parent": self.parent})
        token = made.storage_source.object
        assert made.upload_url.endswith(TOKEN_PATH + token)
        assert made.storage_source.generation == 0
        await send(self.app, self.settings, "PUT", TOKEN_PATH + token, body=b"zip-bytes")
        return token

    def function(self, token: str, name: str = "") -> dict[str, Any]:
        return {
            "name": name,
            "build_config": {
                "runtime": "python312",
                "entry_point": "hello",
                "source": {"storage_source": {"object": token}},
            },
            "service_config": {"available_memory": "256M", "timeout_seconds": 30},
        }

    async def create(self, function_id: str) -> Any:
        token = await self.source()
        return await self.call(
            "CreateFunction",
            {"parent": self.parent, "function": self.function(token), "function_id": function_id},
        )


@pytest.fixture
async def door(
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    on: None,  # noqa: F811 (the fixture)
) -> AsyncIterator[Door]:
    as_key(monkeypatch, "fn-")
    server = grpc.aio.server()
    server.add_generic_rpc_handlers(served.grpc_handlers(cloud.state.sessions, cloud_settings))
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
        yield Door(channel, cloud, cloud_settings)
    await server.stop(None)


def unpack(packed: Any, name: str) -> Any:
    inner = served.classes()[name]()
    assert packed.Unpack(inner), packed.type_url
    return inner


async def test_a_function_is_made_read_listed_changed_and_removed(door: Door) -> None:
    operation = await door.create("fn-one")
    name = f"{door.parent}/functions/fn-one"
    assert operation.name.startswith(f"{door.parent}/operations/")
    assert not operation.done
    assert not operation.HasField("response")
    metadata = unpack(operation.metadata, "OperationMetadata")
    assert (metadata.verb, metadata.target, metadata.api_version) == ("create", name, "v2")
    request = any_pb2.Any.FromString(metadata.request_resource.SerializeToString())
    sent: Any = served.classes()["Function"]()
    assert request.type_url == f"type.googleapis.com/{served.PACKAGE}.Function"
    sent.ParseFromString(request.value)
    assert (sent.name, sent.build_config.entry_point) == (name, "hello")

    got = await door.call("GetFunction", {"name": name})
    assert (got.name, got.state, got.service_config.timeout_seconds) == (name, 3, 30)
    listed = await door.call("ListFunctions", {"parent": door.parent, "page_size": 5})
    assert [item.name for item in listed.functions] == [name]
    download = await door.call("GenerateDownloadUrl", {"name": name})
    assert download.download_url.endswith(
        TOKEN_PATH + got.build_config.source.storage_source.object
    )

    busy = {"function": {"name": name, "description": "d"}}
    assert (await door.refused("UpdateFunction", busy))[1].startswith("The function is busy")

    removed = await door.call("DeleteFunction", {"name": name})
    assert removed.done
    assert removed.response.Is(empty_pb2.Empty.DESCRIPTOR)
    assert unpack(removed.metadata, "OperationMetadata").verb == "delete"
    gone = await door.refused("GetFunction", {"name": name})
    assert gone[0] == grpc.StatusCode.NOT_FOUND
    assert gone == await door.as_rest("GET", name)


async def test_a_change_takes_its_mask_and_redeploys(door: Door) -> None:
    await door.create("fn-one")
    name = f"{door.parent}/functions/fn-one"
    async with door.app.state.sessions.begin() as session:
        row = await store.function_row(session, "p", door.settings.cloud_region, "fn-one")
        assert row is not None
        row.state = "ACTIVE"
    changed = await door.call(
        "UpdateFunction",
        {
            "function": {"name": name, "description": "new words"},
            "update_mask": {"paths": ["description"]},
        },
    )
    assert unpack(changed.metadata, "OperationMetadata").verb == "update"
    assert (await door.call("GetFunction", {"name": name})).description == "new words"


async def test_the_runtimes_are_listed(door: Door) -> None:
    listed = await door.call("ListRuntimes", {"parent": door.parent})
    assert [(item.name, item.environment) for item in listed.runtimes] == [("python312", 2)]


async def test_a_running_operation_is_read_back(door: Door) -> None:
    """The lead's Operations handler reads an operation through the door and packs it with
    `packed_of`; this does the same."""
    operation = await door.create("fn-one")
    reply = await send(door.app, door.settings, "GET", f"/v2/{operation.name}")
    read = rest.message_of(reply, served.classes()["Operation"], served.packed_of(reply))
    assert read == operation


async def test_a_finished_operation_holds_its_function(door: Door) -> None:
    name = f"{door.parent}/functions/fn-one"
    reply: dict[str, Any] = {
        "name": f"{door.parent}/operations/x",
        "metadata": {"target": name, "verb": "create"},
        "done": True,
        "response": {"name": name, "state": "ACTIVE"},
    }
    read: Any = rest.message_of(reply, served.classes()["Operation"], served.packed_of(reply))
    assert unpack(read.response, "Function").name == name
    assert not unpack(read.metadata, "OperationMetadata").HasField("request_resource")
    assert served.packed_of({"name": "x"}) == {}
    assert served.packed_of({"metadata": {"target": "projects/p/services/s"}}) == {}


@pytest.mark.parametrize(
    ("method", "fields", "verb", "path", "query"),
    [
        ("GetFunction", {"name": "{p}/functions/fn-none"}, "GET", "{p}/functions/fn-none", ""),
        ("GetFunction", {"name": "{p}/functions/other"}, "GET", "{p}/functions/other", ""),
        (
            "DeleteFunction",
            {"name": "{p}/functions/fn-none"},
            "DELETE",
            "{p}/functions/fn-none",
            "",
        ),
        ("ListFunctions", {"parent": "{p}", "filter": "a"}, "GET", "{p}/functions", "filter=a"),
        ("ListFunctions", {"parent": "{p}", "order_by": "a"}, "GET", "{p}/functions", "orderBy=a"),
        ("ListRuntimes", {"parent": "{p}", "filter": "a"}, "GET", "{p}/runtimes", "filter=a"),
        (
            "ListRuntimes",
            {"parent": "projects/p/locations/nowhere"},
            "GET",
            "projects/p/locations/nowhere/runtimes",
            "",
        ),
    ],
)
async def test_a_refusal_is_the_door_s(
    door: Door, method: str, fields: dict[str, Any], verb: str, path: str, query: str
) -> None:
    filled = {key: value.replace("{p}", door.parent) for key, value in fields.items()}
    expected = await door.as_rest(verb, path.replace("{p}", door.parent), query)
    assert await door.refused(method, filled) == expected


@pytest.mark.parametrize(
    ("method", "fields"),
    [
        ("GetFunction", {"name": "projects/p/locations/l/operations/x"}),
        ("ListFunctions", {"parent": "projects/p"}),
        ("UpdateFunction", {}),
        ("GenerateUploadUrl", {"parent": ""}),
    ],
)
async def test_a_name_of_another_shape_is_not_found(
    door: Door, method: str, fields: dict[str, Any]
) -> None:
    assert (await door.refused(method, fields))[0] == grpc.StatusCode.NOT_FOUND


async def test_a_mask_with_no_json_form_is_refused(door: Door) -> None:
    fields = {
        "function": {"name": f"{door.parent}/functions/fn-one"},
        "update_mask": {"paths": ["buildConfig"]},
    }
    code, message = await door.refused("UpdateFunction", fields)
    assert (code, message) == (grpc.StatusCode.INVALID_ARGUMENT, served.UNREADABLE.message)


async def test_a_first_generation_upload_is_refused(door: Door) -> None:
    expected = await door.as_rest(
        "POST",
        f"{door.parent}/functions:generateUploadUrl",
        body=b'{"environment": "GEN_1"}',
    )
    got = await door.refused("GenerateUploadUrl", {"parent": door.parent, "environment": 1})
    assert got == expected
    assert got[0] == grpc.StatusCode.UNIMPLEMENTED


async def test_functions_switched_off_are_refused_as_the_door_does(
    door: Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOOGLE_FUNCTIONS_ENABLED", "false")
    path = f"{door.parent}/functions"
    fields = {"parent": door.parent, "function_id": "fn-one"}
    expected = await door.as_rest("POST", path, "functionId=fn-one", b"{}")
    assert await door.refused("CreateFunction", fields) == expected
    assert "Functions are off" in expected[1]
    upload = await door.as_rest("POST", f"{path}:generateUploadUrl", body=b"{}")
    assert await door.refused("GenerateUploadUrl", {"parent": door.parent}) == upload


async def test_a_call_with_no_key_is_refused_as_the_door_does(
    door: Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()
    got = await door.refused("ListFunctions", {"parent": door.parent}, ())
    assert got == await door.as_rest("GET", f"{door.parent}/functions")
    assert got[0] == grpc.StatusCode.UNAUTHENTICATED
