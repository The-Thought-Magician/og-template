"""Artifact Registry over a real local gRPC channel: each call gets the answer, the refusal and the
key check of the JSON door, which is asked the same thing in the same test."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import grpc
import httpx
import pytest
from fastapi import FastAPI
from google.protobuf import json_format
from google.protobuf.message import Message

from app.cloud import keys
from app.cloud.call import Refused
from app.cloud.compute import google_registry
from app.cloud.compute import grpc_google_registry as door_grpc
from app.cloud.compute.settings_registry import RegistrySettings
from app.cloud.grpc import calls
from tests.cloud.test_compute_google_containers_http import self_signed
from tests.cloud.test_compute_google_registry_http import DIGEST, IMAGE, NEXT, add_image

PARENT = "projects/p1/locations/us"
REPO = f"{PARENT}/repositories/r1"
PACKAGE = f"{REPO}/packages/team%2Fapi"
BASE = f"/v1/{PARENT}/repositories"


@dataclass
class Door:
    """The two doors of one app, signed in with the same key."""

    channel: grpc.aio.Channel
    rest: httpx.AsyncClient
    token: str

    async def call(self, method: str, request: dict[str, Any], token: str | None = None) -> Any:
        rows = door_grpc.SERVICES[door_grpc.SERVICE][1]
        _, request_name, response_name = next(row for row in rows if row[0] == method)
        return await self.send(
            method,
            json_format.ParseDict(request, door_grpc._cls(request_name)()),
            door_grpc._cls(response_name),
            token,
        )

    async def send(
        self, method: str, request: Message, response: type[Message], token: str | None = None
    ) -> Any:
        stub = self.channel.unary_unary(
            f"/{door_grpc.SERVICE}/{method}",
            request_serializer=type(request).SerializeToString,
            response_deserializer=response.FromString,
        )
        return await stub(request, metadata=(("authorization", f"Bearer {token or self.token}"),))

    async def refusal(
        self, method: str, request: dict[str, Any], token: str | None = None
    ) -> tuple[grpc.StatusCode, str]:
        with pytest.raises(grpc.aio.AioRpcError) as failed:
            await self.call(method, request, token)
        return failed.value.code(), str(failed.value.details())


def as_grpc(response: httpx.Response) -> tuple[grpc.StatusCode, str]:
    """A refusal of the JSON door, as the status and message that gRPC must give for it."""
    error = response.json()["error"]
    refused = Refused(error["status"], error["message"], response.status_code)
    return calls.status_of(refused), error["message"]


def as_json(message: Message) -> dict[str, Any]:
    return json_format.MessageToDict(message)


@pytest.fixture
async def door(
    cloud: FastAPI, cloud_settings: Any, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Door]:
    on = RegistrySettings(registry_enabled=True)
    monkeypatch.setattr(google_registry, "registry_settings", lambda: on)
    async with cloud.state.sessions.begin() as session:
        file = json.loads(await keys.make_google(session, cloud_settings, None, registry="p1/"))
    token = self_signed(file, "https://artifactregistry.googleapis.com/")
    server = grpc.aio.server()
    server.add_generic_rpc_handlers(door_grpc.grpc_handlers(cloud.state.sessions, cloud_settings))
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    async with (
        grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=cloud),
            base_url="http://artifactregistry.localhost",
            headers={"authorization": f"Bearer {token}"},
        ) as rest,
    ):
        yield Door(channel, rest, token)
    await server.stop(None)


async def make_repo(door: Door) -> Any:
    return await door.call(
        "CreateRepository",
        {
            "parent": PARENT,
            "repositoryId": "r1",
            "repository": {"format": "DOCKER", "description": "first", "labels": {"a": "b"}},
        },
    )


async def test_a_created_repository_is_an_operation_that_both_doors_read_back(door: Door) -> None:
    operation = await make_repo(door)
    assert operation.done is True
    assert operation.name.startswith(f"{PARENT}/operations/")
    assert operation.response.type_url.endswith(f"/{door_grpc.PACKAGE}.Repository")
    made = door_grpc._cls("Repository").FromString(operation.response.value)
    got = await door.call("GetRepository", {"name": REPO})
    assert got == made
    want = (await door.rest.get(f"/v1/{REPO}")).json()
    assert as_json(got)["registryUri"] == want["registryUri"]
    assert (as_json(got)["description"], as_json(got)["format"]) == ("first", "DOCKER")
    listed = await door.call("ListRepositories", {"parent": PARENT, "pageSize": 5})
    assert list(listed.repositories) == [got]


async def test_an_updated_repository_is_the_repository_itself(door: Door) -> None:
    await make_repo(door)
    changed = await door.call(
        "UpdateRepository",
        {
            "repository": {"name": REPO, "dockerConfig": {"immutableTags": True}},
            "updateMask": "dockerConfig.immutableTags,description",
        },
    )
    assert changed.name == REPO
    assert changed.docker_config.immutable_tags is True
    assert changed.description == ""
    assert (await door.rest.get(f"/v1/{REPO}")).json()["dockerConfig"] == {"immutableTags": True}


async def test_a_deleted_repository_is_a_done_operation_and_is_gone(door: Door) -> None:
    await make_repo(door)
    operation = await door.call("DeleteRepository", {"name": REPO})
    assert operation.done is True
    assert operation.name.startswith(f"{PARENT}/operations/")
    refused = await door.refusal("GetRepository", {"name": REPO})
    assert refused == as_grpc(await door.rest.get(f"/v1/{REPO}"))
    assert refused[0] is grpc.StatusCode.NOT_FOUND


async def test_images_packages_and_tags_are_read_and_changed(door: Door, cloud: FastAPI) -> None:
    await make_repo(door)
    await add_image(cloud, [DIGEST, NEXT])
    images = await door.call("ListDockerImages", {"parent": REPO, "pageSize": 1})
    assert len(images.docker_images) == 1
    assert images.next_page_token
    encoded = f"{REPO}/dockerImages/team%2Fapi@{DIGEST}"
    one = await door.call("GetDockerImage", {"name": encoded})
    assert one == images.docker_images[0]
    packages = await door.call("ListPackages", {"parent": REPO})
    assert [item.display_name for item in packages.packages] == [IMAGE]
    assert await door.call("GetPackage", {"name": PACKAGE}) == packages.packages[0]
    version = f"{PACKAGE}/versions/{NEXT}"
    made = await door.call(
        "CreateTag", {"parent": PACKAGE, "tagId": "v2", "tag": {"version": version}}
    )
    assert (made.name, made.version) == (f"{PACKAGE}/tags/v2", version)
    moved = await door.call(
        "UpdateTag",
        {"tag": {"name": made.name, "version": f"{PACKAGE}/versions/{DIGEST}"}},
    )
    assert await door.call("GetTag", {"name": made.name}) == moved
    tags = await door.call("ListTags", {"parent": PACKAGE})
    assert [tag.name for tag in tags.tags] == [f"{PACKAGE}/tags/v1", made.name]
    await door.call("DeleteTag", {"name": made.name})
    assert len((await door.call("ListTags", {"parent": PACKAGE})).tags) == 1
    gone = await door.call("DeletePackage", {"name": PACKAGE})
    assert gone.done is True
    assert not (await door.call("ListPackages", {"parent": REPO})).packages


@pytest.mark.parametrize(
    ("method", "request_body", "verb", "path"),
    [
        ("UpdatePackage", {"package": {"name": PACKAGE}}, "PATCH", PACKAGE),
        ("GetIamPolicy", {"resource": REPO}, "GET", f"{REPO}:getIamPolicy"),
        ("SetIamPolicy", {"resource": REPO, "policy": {}}, "POST", f"{REPO}:setIamPolicy"),
        (
            "TestIamPermissions",
            {"resource": REPO, "permissions": ["x"]},
            "POST",
            f"{REPO}:testIamPermissions",
        ),
    ],
)
async def test_a_method_the_json_door_refuses_is_refused_the_same_way(
    door: Door, method: str, request_body: dict[str, Any], verb: str, path: str
) -> None:
    await make_repo(door)
    assert await door.refusal(method, request_body) == as_grpc(
        await door.rest.request(verb, f"/v1/{path}")
    )


async def test_a_bad_token_is_refused_as_the_json_door_refuses_it(door: Door) -> None:
    refused = await door.refusal("GetRepository", {"name": REPO}, token="not-a-token")
    assert refused[0] is grpc.StatusCode.UNAUTHENTICATED
    assert refused == as_grpc(
        await door.rest.get(f"/v1/{REPO}", headers={"authorization": "Bearer not-a-token"})
    )


async def test_a_write_outside_the_keys_prefix_is_denied(door: Door) -> None:
    other = "projects/p2/locations/us"
    refused = await door.refusal(
        "CreateRepository",
        {"parent": other, "repositoryId": "r1", "repository": {"format": "DOCKER"}},
    )
    assert refused[0] is grpc.StatusCode.PERMISSION_DENIED
    assert refused == as_grpc(
        await door.rest.post(
            f"/v1/{other}/repositories", params={"repositoryId": "r1"}, json={"format": "DOCKER"}
        )
    )


async def test_an_unknown_repository_is_not_found(door: Door) -> None:
    refused = await door.refusal("GetRepository", {"name": REPO})
    assert refused[0] is grpc.StatusCode.NOT_FOUND
    assert refused == as_grpc(await door.rest.get(f"/v1/{REPO}"))


@pytest.mark.parametrize("name", [f"{REPO}/nothings/x", "nonsense", ""])
async def test_a_name_of_the_wrong_shape_is_not_found(door: Door, name: str) -> None:
    assert await door.refusal("GetRepository", {"name": name}) == (
        grpc.StatusCode.NOT_FOUND,
        door_grpc.UNKNOWN,
    )


async def test_a_switched_off_registry_is_refused_as_the_json_door_refuses_it(
    door: Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    off = RegistrySettings(registry_enabled=False)
    monkeypatch.setattr(google_registry, "registry_settings", lambda: off)
    refused = await door.refusal("ListRepositories", {"parent": PARENT})
    assert refused == (grpc.StatusCode.FAILED_PRECONDITION, google_registry.OFF)
    assert refused == as_grpc(await door.rest.get(BASE))


async def test_a_mask_with_no_json_form_is_invalid(door: Door) -> None:
    request: Any = door_grpc._cls("UpdateRepositoryRequest")()
    request.repository.name = REPO
    request.update_mask.paths.append("dockerConfig")
    with pytest.raises(grpc.aio.AioRpcError) as failed:
        await door.send("UpdateRepository", request, door_grpc._cls("Repository"))
    assert failed.value.code() is grpc.StatusCode.INVALID_ARGUMENT
