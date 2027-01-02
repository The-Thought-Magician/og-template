"""Cloud Run v2 over a real local gRPC channel: each call gets the answer, the refusal and the key
check of the JSON door, which is asked the same thing in the same test.

The fake driver and the self-signed token are those of the REST tests, so nothing starts.
"""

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
from app.cloud.compute import grpc_google
from app.cloud.grpc import calls
from tests.cloud.test_compute_google_containers_http import (
    BASE,
    IMAGE,
    RUN,
    FakeDriver,
    fake,  # noqa: F401
    self_signed,
    service,
)

PARENT = "projects/p1/locations/us-central1"
V2 = "google.cloud.run.v2"
WEB = f"{PARENT}/services/app-web"


@dataclass
class Door:
    """The two doors of one app, signed in with the same key."""

    channel: grpc.aio.Channel
    rest: httpx.AsyncClient
    token: str

    async def call(
        self, service_name: str, method: str, request: dict[str, Any], token: str | None = None
    ) -> Message:
        _, rows = grpc_google.SERVICES[f"{V2}.{service_name}"]
        _, request_name, response_name = next(row for row in rows if row[0] == method)
        request_cls = grpc_google._cls(request_name)
        response_cls = grpc_google._cls(response_name)
        stub = self.channel.unary_unary(
            f"/{V2}.{service_name}/{method}",
            request_serializer=request_cls.SerializeToString,
            response_deserializer=response_cls.FromString,
        )
        return await stub(
            json_format.ParseDict(request, request_cls()),
            metadata=(("authorization", f"Bearer {token or self.token}"),),
        )

    async def refusal(
        self, service_name: str, method: str, request: dict[str, Any], token: str | None = None
    ) -> tuple[grpc.StatusCode, str]:
        with pytest.raises(grpc.aio.AioRpcError) as failed:
            await self.call(service_name, method, request, token)
        return failed.value.code(), str(failed.value.details())


def as_grpc(response: httpx.Response) -> tuple[grpc.StatusCode, str]:
    """A refusal of the JSON door, as the status and message that gRPC must give for it."""
    error = response.json()["error"]
    refused = Refused(error["status"], error["message"], response.status_code)
    return calls.status_of(refused), error["message"]


def as_json(message: Message) -> dict[str, Any]:
    return json_format.MessageToDict(message)


@pytest.fixture
async def door(cloud: FastAPI, cloud_settings: Any) -> AsyncIterator[Door]:
    async with cloud.state.sessions.begin() as session:
        file = json.loads(await keys.make_google(session, cloud_settings, "app-", cloudrun="app-"))
    token = self_signed(file, RUN)
    server = grpc.aio.server()
    server.add_generic_rpc_handlers(grpc_google.grpc_handlers(cloud.state.sessions, cloud_settings))
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    async with (
        grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=cloud),
            base_url="http://test",
            headers={"authorization": f"Bearer {token}"},
        ) as rest,
    ):
        yield Door(channel, rest, token)
    await server.stop(None)


def create_service(name: str = "app-web", image: str = IMAGE) -> dict[str, Any]:
    return {"parent": PARENT, "serviceId": name, "service": service(image)}


def unpacked(operation: Message, field: str, resource: str) -> dict[str, Any]:
    """The resource packed in an operation's Any field, which must name its type."""
    packed = getattr(operation, field)
    assert packed.type_url == f"type.googleapis.com/{V2}.{resource}"
    return as_json(grpc_google._cls(resource).FromString(packed.value))


async def test_a_created_service_is_an_operation_that_the_json_door_reads_back(
    door: Door,
    fake: FakeDriver,  # noqa: F811
) -> None:
    operation: Any = await door.call("Services", "CreateService", create_service())
    assert operation.done is True
    assert operation.name.startswith(f"{PARENT}/operations/run-")
    assert unpacked(operation, "response", "Service")["name"] == WEB
    assert "createTime" in unpacked(operation, "metadata", "Service")
    read = await door.rest.get(f"/v2/{operation.name}")
    assert read.status_code == 200
    assert read.json()["name"] == operation.name
    assert read.json()["done"] is True
    assert any(call[0] == "run" for call in fake.calls)


async def test_a_service_read_over_grpc_has_the_fields_the_json_door_gives(door: Door) -> None:
    await door.call("Services", "CreateService", create_service())
    got = as_json(await door.call("Services", "GetService", {"name": WEB}))
    want = (await door.rest.get(f"{BASE}/services/app-web")).json()
    for key in ("name", "uid", "generation", "uri", "etag", "latestReadyRevision", "template"):
        assert got[key] == want[key], key
    listed = as_json(await door.call("Services", "ListServices", {"parent": PARENT}))
    assert [item["name"] for item in listed["services"]] == [WEB]


async def test_an_updated_service_has_a_new_revision_that_is_read_listed_and_deleted(
    door: Door,
) -> None:
    await door.call("Services", "CreateService", create_service())
    first = as_json(await door.call("Services", "GetService", {"name": WEB}))
    old = f"{WEB}/revisions/{first['latestReadyRevision'].rsplit('/', 1)[-1]}"
    changed = {"name": WEB, **service("docker.io/library/nginx:1.28")}
    operation: Any = await door.call("Services", "UpdateService", {"service": changed})
    new = unpacked(operation, "response", "Service")["latestReadyRevision"]
    assert new != first["latestReadyRevision"]
    got = as_json(await door.call("Revisions", "GetRevision", {"name": old}))
    assert got["name"] == old
    listed = as_json(await door.call("Revisions", "ListRevisions", {"parent": WEB}))
    assert len(listed["revisions"]) == 2
    deleted: Any = await door.call("Revisions", "DeleteRevision", {"name": old})
    assert unpacked(deleted, "response", "Revision")["name"] == old
    gone: Any = await door.call("Services", "DeleteService", {"name": WEB})
    assert gone.done is True
    assert (await door.rest.get(f"{BASE}/services/app-web")).status_code == 404


async def test_a_job_is_read_and_its_executions_and_tasks_answer_as_the_json_door_does(
    door: Door,
) -> None:
    job = {"template": {"template": {"containers": [{"image": IMAGE}]}}}
    await door.call("Jobs", "CreateJob", {"parent": PARENT, "jobId": "app-job", "job": job})
    name = f"{PARENT}/jobs/app-job"
    assert as_json(await door.call("Jobs", "GetJob", {"name": name}))["name"] == name
    listed = as_json(await door.call("Jobs", "ListJobs", {"parent": PARENT, "pageSize": 5}))
    assert [item["name"] for item in listed["jobs"]] == [name]
    executions = await door.call("Executions", "ListExecutions", {"parent": name})
    assert as_json(executions) == {}
    assert (await door.rest.get(f"{BASE}/jobs/app-job/executions")).json() == {"executions": []}
    execution = f"{name}/executions/e1"
    assert await door.refusal("Tasks", "ListTasks", {"parent": execution}) == as_grpc(
        await door.rest.get(f"{BASE}/jobs/app-job/executions/e1/tasks")
    )
    assert await door.refusal("Jobs", "RunJob", {"name": name}) == as_grpc(
        await door.rest.post(f"{BASE}/jobs/app-job:run", json={})
    )
    changed = {"name": name, **job, "labels": {"team": "a"}}
    updated: Any = await door.call("Jobs", "UpdateJob", {"job": changed})
    assert unpacked(updated, "response", "Job")["labels"] == {"team": "a"}
    deleted: Any = await door.call("Jobs", "DeleteJob", {"name": name})
    assert deleted.done is True


async def test_a_worker_pool_is_made_and_read(door: Door) -> None:
    pool = {"template": {"containers": [{"image": IMAGE}]}}
    await door.call(
        "WorkerPools",
        "CreateWorkerPool",
        {"parent": PARENT, "workerPoolId": "app-pool", "workerPool": pool},
    )
    name = f"{PARENT}/workerPools/app-pool"
    got = as_json(await door.call("WorkerPools", "GetWorkerPool", {"name": name}))
    assert got["name"] == name
    assert got["template"]["containers"][0]["image"] == IMAGE


async def test_a_stale_etag_is_a_conflict_as_the_json_door_refuses_it(door: Door) -> None:
    await door.call("Services", "CreateService", create_service())
    refused = await door.refusal("Services", "DeleteService", {"name": WEB, "etag": "old"})
    assert refused[0] is grpc.StatusCode.ABORTED
    assert refused == as_grpc(
        await door.rest.delete(f"{BASE}/services/app-web", params={"etag": "old"})
    )


async def test_validate_only_is_refused_as_the_json_door_refuses_it(door: Door) -> None:
    refused = await door.refusal(
        "Services", "CreateService", {**create_service(), "validateOnly": True}
    )
    assert refused[0] is grpc.StatusCode.UNIMPLEMENTED
    assert refused == as_grpc(
        await door.rest.post(
            f"{BASE}/services",
            params={"serviceId": "app-web", "validateOnly": "true"},
            json=service(),
        )
    )


async def test_a_bad_token_is_refused_as_the_json_door_refuses_it(door: Door) -> None:
    refused = await door.refusal("Services", "GetService", {"name": WEB}, token="not-a-token")
    assert refused[0] is grpc.StatusCode.UNAUTHENTICATED
    assert refused == as_grpc(
        await door.rest.get(
            f"{BASE}/services/app-web", headers={"authorization": "Bearer not-a-token"}
        )
    )


async def test_a_write_outside_the_keys_prefix_is_denied_and_starts_nothing(
    door: Door,
    fake: FakeDriver,  # noqa: F811
) -> None:
    refused = await door.refusal("Services", "CreateService", create_service("web"))
    assert refused[0] is grpc.StatusCode.PERMISSION_DENIED
    assert fake.calls == []


@pytest.mark.parametrize("name", [f"{WEB}/nothings/x", f"{PARENT}/jobs/app-web", "nonsense", ""])
async def test_a_name_of_the_wrong_shape_is_not_found_as_an_unknown_path_is(
    door: Door, name: str
) -> None:
    unknown = as_grpc(await door.rest.get(f"{BASE}/services/app-web/nothings/x"))
    assert unknown[0] is grpc.StatusCode.NOT_FOUND
    assert await door.refusal("Services", "GetService", {"name": name}) == unknown


async def test_a_switched_off_cloud_run_is_refused_as_the_json_door_refuses_it(
    door: Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLOUD_RUN_CONTAINERS")
    refused = await door.refusal("Services", "CreateService", create_service())
    assert refused[0] is grpc.StatusCode.FAILED_PRECONDITION
    assert refused == as_grpc(
        await door.rest.post(f"{BASE}/services", params={"serviceId": "app-web"}, json=service())
    )


@pytest.mark.parametrize(
    ("service_name", "collection", "resource"),
    [
        ("Services", "services", "app-web"),
        ("Jobs", "jobs", "app-job"),
        ("WorkerPools", "workerPools", "app-pool"),
    ],
)
async def test_the_iam_methods_get_the_json_doors_refusal(
    door: Door, service_name: str, collection: str, resource: str
) -> None:
    request = {"resource": f"{PARENT}/{collection}/{resource}"}
    path = f"{BASE}/{collection}/{resource}"
    want = as_grpc(await door.rest.get(f"{path}:getIamPolicy"))
    assert want[0] is grpc.StatusCode.UNIMPLEMENTED
    for method in ("GetIamPolicy", "SetIamPolicy", "TestIamPermissions"):
        assert await door.refusal(service_name, method, request) == want, method


@pytest.mark.parametrize("method", ["GetExecution", "DeleteExecution", "CancelExecution"])
async def test_an_execution_call_gets_the_json_doors_answer(door: Door, method: str) -> None:
    path = f"{BASE}/jobs/app-job/executions/e1"
    verb, url = {
        "GetExecution": ("GET", path),
        "DeleteExecution": ("DELETE", path),
        "CancelExecution": ("POST", f"{path}:cancel"),
    }[method]
    want = as_grpc(await door.rest.request(verb, url))
    request = {"name": f"{PARENT}/jobs/app-job/executions/e1"}
    assert await door.refusal("Executions", method, request) == want


async def test_the_operations_service_is_left_to_the_shared_handler(door: Door) -> None:
    stub = door.channel.unary_unary("/google.longrunning.Operations/GetOperation")
    with pytest.raises(grpc.aio.AioRpcError) as failed:
        await stub(b"")
    assert failed.value.code() is grpc.StatusCode.UNIMPLEMENTED
