"""Cloud Build over real gRPC, on a local channel: builds and triggers are made, read, listed,
changed, run and removed, and each answer and refusal is the one the REST door gives for the same
call. The sign-in is a key with a name prefix, except where the real one refuses, and the builds
stay queued, as nothing runs them here."""

from collections.abc import AsyncIterator
from typing import Any

import grpc
import pytest
from fastapi import FastAPI

from app.cloud.call import Refused
from app.cloud.compute import grpc_google_build as build_grpc
from app.cloud.grpc import calls, rest
from app.config import Settings
from tests.cloud.test_compute_google_calls import (  # noqa: F401 (`on` is a fixture, used by name)
    as_key,
    on,
    send,
    upload,
)

SERVICE = "google.devtools.cloudbuild.v1.CloudBuild"
STEP = {"name": "alpine:3.20", "args": ["echo"]}
MISSING = "00000000-0000-0000-0000-000000000000"


class Door:
    def __init__(self, channel: grpc.aio.Channel) -> None:
        self.channel = channel

    async def call(
        self, method: str, fields: dict[str, Any], metadata: tuple[tuple[str, str], ...] = ()
    ) -> Any:
        request, response = next(
            (q, r) for name, q, r in build_grpc.SERVICES[SERVICE][1] if name == method
        )
        stub = self.channel.unary_unary(
            f"/{SERVICE}/{method}",
            request_serializer=build_grpc._cls(request).SerializeToString,
            response_deserializer=build_grpc._cls(response).FromString,
        )
        return await stub(build_grpc._cls(request)(**fields), metadata=metadata)

    async def refusal(
        self, method: str, fields: dict[str, Any], metadata: tuple[tuple[str, str], ...] = ()
    ) -> tuple[grpc.StatusCode, str]:
        with pytest.raises(grpc.aio.AioRpcError) as refused:
            await self.call(method, fields, metadata)
        return refused.value.code(), str(refused.value.details())


@pytest.fixture
async def door(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Door]:
    server = grpc.aio.server()
    server.add_generic_rpc_handlers(
        tuple(build_grpc.grpc_handlers(cloud.state.sessions, cloud_settings))
    )
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    channel = grpc.aio.insecure_channel(f"127.0.0.1:{port}")
    yield Door(channel)
    await channel.close()
    await server.stop(None)


async def rest_refusal(
    cloud: FastAPI, settings: Settings, method: str, path: str, body: bytes = b""
) -> tuple[grpc.StatusCode, str]:
    """What the JSON door refuses the call with, as the status gRPC gives it."""
    with pytest.raises(Refused) as refused:
        await send(cloud, settings, method, path, body=body)
    return calls.status_of(refused.value), refused.value.message


def parent_of(settings: Settings) -> str:
    return f"projects/p/locations/{settings.cloud_region}"


async def made_build(door: Door, cloud: FastAPI, settings: Settings) -> Any:
    token = await upload(cloud, settings, settings.cloud_region)
    build = {
        "source": {"storage_source": {"object": token}},
        "steps": [STEP],
        "timeout": {"seconds": 60},
        "tags": ["one"],
    }
    return await door.call("CreateBuild", {"parent": parent_of(settings), "build": build})


def metadata_of(operation: Any) -> Any:
    inner = build_grpc._cls("BuildOperationMetadata")()
    assert operation.metadata.Unpack(inner), operation.metadata.type_url
    return inner


async def test_a_build_is_made_read_listed_cancelled_and_retried(
    door: Door,
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    on: None,
) -> None:
    as_key(monkeypatch, "fn-")
    parent = parent_of(cloud_settings)
    operation = await made_build(door, cloud, cloud_settings)
    build_id = metadata_of(operation).build.id
    assert operation.name == f"{parent}/operations/{build_id}"
    assert not operation.done
    name = f"{parent}/builds/{build_id}"
    got = await door.call("GetBuild", {"name": name})
    assert (got.id, got.name, got.tags, got.timeout.seconds) == (build_id, name, ["one"], 60)
    listed = await door.call("ListBuilds", {"parent": parent, "page_size": 5})
    assert [item.id for item in listed.builds] == [build_id]
    cancelled = await door.call("CancelBuild", {"name": name})
    statuses = cancelled.DESCRIPTOR.fields_by_name["status"].enum_type.values_by_number
    assert statuses[cancelled.status].name == "CANCELLED"
    again = await door.call("RetryBuild", {"name": name})
    assert metadata_of(again).build.id != build_id
    # The REST door reads the same operation back, and its reply packs into the same message.
    read = await send(cloud, cloud_settings, "GET", f"/v1/{operation.name}")
    assert read["done"] is True
    packed = rest.message_of(read, build_grpc._cls("Operation"), build_grpc.packed_of(read))
    assert metadata_of(packed).build.id == build_id


async def test_a_global_build_is_named_by_its_project_and_id(
    door: Door,
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    on: None,
) -> None:
    as_key(monkeypatch, "fn-")
    listed = await door.call("ListBuilds", {"project_id": "p"})
    assert list(listed.builds) == []
    got = await door.refusal("GetBuild", {"project_id": "p", "id": MISSING})
    assert got == await rest_refusal(
        cloud, cloud_settings, "GET", f"/v1/projects/p/builds/{MISSING}"
    )
    assert got[0] == grpc.StatusCode.NOT_FOUND


async def test_a_trigger_is_made_read_listed_changed_run_and_removed(
    door: Door, cloud: FastAPI, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    trigger = {"name": "fn-a", "build": {"steps": [STEP]}}
    made = await door.call("CreateBuildTrigger", {"project_id": "p", "trigger": trigger})
    assert made.resource_name == f"projects/p/triggers/{made.id}"
    ids = {"project_id": "p", "trigger_id": made.id}
    assert (await door.call("GetBuildTrigger", ids)).name == "fn-a"
    assert (await door.call("GetBuildTrigger", {"name": made.resource_name})).id == made.id
    listed = await door.call("ListBuildTriggers", {"project_id": "p", "page_size": 1})
    assert [item.id for item in listed.triggers] == [made.id]
    changed = await door.call(
        "UpdateBuildTrigger",
        ids
        | {
            "trigger": {"description": "new", "name": "fn-a"},
            "update_mask": {"paths": ["description"]},
        },
    )
    assert (changed.description, list(changed.build.steps[0].args)) == ("new", ["echo"])
    named = {"resource_name": made.resource_name, "name": "fn-b", "build": {"steps": [STEP]}}
    assert (await door.call("UpdateBuildTrigger", {"trigger": named})).name == "fn-b"
    run = await door.call("RunBuildTrigger", ids | {"source": {"substitutions": {"_WHO": "world"}}})
    assert metadata_of(run).build.build_trigger_id == made.id
    await door.call("DeleteBuildTrigger", ids)
    assert (await door.refusal("GetBuildTrigger", ids))[0] == grpc.StatusCode.NOT_FOUND


@pytest.mark.parametrize(
    ("method", "fields", "path"),
    [
        ("ApproveBuild", {"name": f"projects/p/builds/{MISSING}"}, f"builds/{MISSING}:approve"),
        (
            "ReceiveTriggerWebhook",
            {"project_id": "p", "trigger": "t", "body": {"data": b"{}"}},
            "triggers/t:webhook",
        ),
    ],
)
async def test_a_call_the_rest_door_refuses_gets_its_refusal(
    door: Door,
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    fields: dict[str, Any],
    path: str,
) -> None:
    as_key(monkeypatch, "fn-")
    got = await door.refusal(method, fields)
    assert got == await rest_refusal(cloud, cloud_settings, "POST", f"/v1/projects/p/{path}")


async def test_a_refused_key_gets_the_rest_status(
    door: Door, cloud: FastAPI, cloud_settings: Settings
) -> None:
    got = await door.refusal(
        "ListBuilds", {"project_id": "p"}, (("authorization", "Bearer no.such.token"),)
    )
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", "/v1/projects/p/builds")
    assert got[0] == grpc.StatusCode.UNAUTHENTICATED == calls.status_of(refused.value)


async def test_a_switched_off_build_service_refuses_as_the_rest_door_does(
    door: Door, cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    as_key(monkeypatch, "fn-")
    monkeypatch.delenv("GOOGLE_FUNCTIONS_ENABLED", raising=False)
    got = await door.refusal("CreateBuild", {"project_id": "p", "build": {"steps": [STEP]}})
    assert got == await rest_refusal(cloud, cloud_settings, "POST", "/v1/projects/p/builds", b"{}")
    assert "Builds are off" in got[1]


@pytest.mark.parametrize(
    ("method", "fields"),
    [
        ("GetBuild", {}),
        ("GetBuild", {"name": "projects/p/triggers/t"}),
        ("GetBuild", {"project_id": "p"}),
        ("GetBuild", {"project_id": "p", "id": "a/b"}),
        ("ListBuilds", {"parent": "folders/f"}),
        ("UpdateBuildTrigger", {"project_id": "p"}),
    ],
)
async def test_a_request_with_no_proper_name_is_not_found(
    door: Door, method: str, fields: dict[str, Any]
) -> None:
    assert await door.refusal(method, fields) == (grpc.StatusCode.NOT_FOUND, build_grpc.UNKNOWN)


def test_a_reply_that_is_not_a_build_operation_packs_nothing() -> None:
    assert build_grpc.packed_of({"name": "x"}) == {}
    assert build_grpc.packed_of({"metadata": {"verb": "create"}}) == {}
