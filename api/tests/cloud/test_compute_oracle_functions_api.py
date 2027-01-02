"""Oracle Functions' calls over the server, signed as the official client signs them.

No container runs here: the invoke tests replace the driver and the client to the container.
"""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.compute import oracle_functions_invoke as invoke
from app.cloud.compute import oracle_functions_rows as rows
from app.cloud.containers.errors import ContainerError

from .secrets_support import body_digest, http_date, oci_signature, rsa_pair, store_key

KEY = "ocid1.tenancy.oc1..aaa/ocid1.user.oc1..bbb/aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99"
LIMITED = (
    "ocid1.tenancy.oc1..aaa/ocid1.user.oc1..ccc/aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99"
)
COMPARTMENT = "ocid1.compartment.oc1..comp"
IMAGE = {"sourceType": "CONTAINER_IMAGE", "image": "registry.example/fn:1"}


@dataclass
class Api:
    http: httpx.AsyncClient
    private: Any
    key: str

    async def send(
        self,
        method: str,
        path: str,
        body: object = None,
        *,
        query: str = "",
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        raw = b"" if body is None else json.dumps(body).encode()
        target = path + (f"?{query}" if query else "")
        sent = _signed(self.private, self.key, method, target, raw) | (headers or {})
        return await self.http.request(method, target, content=raw, headers=sent)


def _signed(private: Any, key: str, method: str, target: str, body: bytes) -> dict[str, str]:
    values = {"date": http_date(datetime.now(UTC)), "host": "test"}
    names = ["(request-target)", "date", "host"]
    if method in ("POST", "PUT", "PATCH"):
        values |= {
            "content-length": str(len(body)),
            "content-type": "application/json",
            "x-content-sha256": body_digest(body),
        }
        names += ["content-length", "content-type", "x-content-sha256"]
    lines = [("(request-target)", f"{method.lower()} {target}")]
    lines += [(name, values[name]) for name in names[1:]]
    params = (
        f'version="1",keyId="{key}",algorithm="rsa-sha256",'
        f'headers="{" ".join(names)}",signature="{oci_signature(private, lines)}"'
    )
    return values | {"authorization": f"Signature {params}"}


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Oracle Functions is on, and the containers are off, unless a test turns them on."""
    monkeypatch.setenv("ORACLE_FUNCTIONS_ENABLED", "true")
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "false")
    rows.settings.cache_clear()


@pytest.fixture
async def http(cloud: FastAPI, on: None) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def api(cloud: FastAPI, http: httpx.AsyncClient) -> Api:
    private, public = rsa_pair()
    await store_key(cloud, id=KEY, cloud="oracle", public_key=public, function_prefix="")
    return Api(http, private, KEY)


async def limited(cloud: FastAPI, http: httpx.AsyncClient) -> Api:
    private, public = rsa_pair()
    await store_key(cloud, id=LIMITED, cloud="oracle", public_key=public, function_prefix="fn-")
    return Api(http, private, LIMITED)


async def made_app(api: Api, name: str = "app-one") -> str:
    answer = await api.send(
        "POST", "/20260325/applications", {"compartmentId": COMPARTMENT, "displayName": name}
    )
    assert answer.status_code == 200, answer.text
    return answer.json()["id"]


async def made_function(api: Api, app_id: str, name: str = "fn-one", **extra: Any) -> str:
    body = {"applicationId": app_id, "displayName": name, "sourceDetails": IMAGE} | extra
    answer = await api.send("POST", "/20260325/functions", body)
    assert answer.status_code == 200, answer.text
    return answer.json()["id"]


async def test_off_answers_503(
    cloud: FastAPI, monkeypatch: pytest.MonkeyPatch, http: httpx.AsyncClient
) -> None:
    monkeypatch.setenv("ORACLE_FUNCTIONS_ENABLED", "false")
    rows.settings.cache_clear()
    private, public = rsa_pair()
    await store_key(cloud, id=KEY, cloud="oracle", public_key=public, function_prefix="")
    answer = await Api(http, private, KEY).send(
        "GET", "/20260325/applications", query="compartmentId=" + COMPARTMENT
    )
    assert answer.status_code == 503
    assert "ORACLE_FUNCTIONS_ENABLED" in answer.json()["message"]


async def test_unsigned_call_is_refused(http: httpx.AsyncClient, api: Api) -> None:
    answer = await http.get("/20260325/applications", params={"compartmentId": COMPARTMENT})
    assert answer.status_code >= 400


async def test_application_create_get_and_list(api: Api) -> None:
    app_id = await made_app(api)
    assert app_id.startswith("ocid1.fnapp.oc1..")
    got = await api.send("GET", f"/20260325/applications/{app_id}")
    assert got.status_code == 200 and got.json()["displayName"] == "app-one"
    listed = await api.send("GET", "/20260325/applications", query=f"compartmentId={COMPARTMENT}")
    assert [item["id"] for item in listed.json()] == [app_id]


async def test_application_refuses_a_vcn_subnet(api: Api) -> None:
    answer = await api.send(
        "POST",
        "/20260325/applications",
        {
            "compartmentId": COMPARTMENT,
            "displayName": "app-one",
            "subnetIds": ["ocid1.subnet.oc1..x"],
        },
    )
    assert answer.status_code == 501
    assert "subnet" in answer.json()["message"].lower()


async def test_list_pages_with_a_sealed_token(api: Api) -> None:
    for number in range(3):
        await made_app(api, f"app-{number}")
    first = await api.send(
        "GET", "/20260325/applications", query=f"compartmentId={COMPARTMENT}&limit=2"
    )
    token = first.headers["opc-next-page"]
    second = await api.send(
        "GET", "/20260325/applications", query=f"compartmentId={COMPARTMENT}&limit=2&page={token}"
    )
    assert len(first.json()) == 2 and len(second.json()) == 1
    other = await api.send(
        "GET",
        "/20260325/applications",
        query=f"compartmentId={COMPARTMENT}&limit=1&displayName=x&page={token}",
    )
    assert other.status_code == 400


async def test_key_prefix_hides_and_refuses_names(
    api: Api, cloud: FastAPI, http: httpx.AsyncClient
) -> None:
    other = await limited(cloud, http)
    refused = await other.send(
        "POST", "/20260325/applications", {"compartmentId": COMPARTMENT, "displayName": "app-one"}
    )
    assert refused.status_code == 403
    app_id = await made_app(api, "app-one")
    hidden = await other.send("GET", f"/20260325/applications/{app_id}")
    assert hidden.status_code == 404


async def test_application_update_merges_and_delete_needs_no_functions(api: Api) -> None:
    app_id = await made_app(api)
    updated = await api.send("PUT", f"/20260325/applications/{app_id}", {"config": {"A": "1"}})
    assert updated.status_code == 200 and updated.json()["config"] == {"A": "1"}
    assert updated.headers["opc-work-request-id"].startswith("ocid1.fnworkrequest.oc1..")
    removed = await api.send("DELETE", f"/20260325/applications/{app_id}")
    assert removed.status_code == 202
    gone = await api.send("GET", f"/20260325/applications/{app_id}")
    assert gone.status_code == 404


async def test_update_refuses_a_name_change(api: Api) -> None:
    app_id = await made_app(api)
    answer = await api.send("PUT", f"/20260325/applications/{app_id}", {"displayName": "other"})
    assert answer.status_code == 400


async def test_change_compartment_moves_the_application(api: Api) -> None:
    app_id = await made_app(api)
    moved = await api.send(
        "POST",
        f"/20260325/applications/{app_id}/actions/changeCompartment",
        {"compartmentId": "ocid1.compartment.oc1..new"},
    )
    assert moved.json()["compartmentId"] == "ocid1.compartment.oc1..new"


async def test_function_is_refused_while_containers_are_off(api: Api) -> None:
    app_id = await made_app(api)
    answer = await api.send(
        "POST",
        "/20260325/functions",
        {"applicationId": app_id, "displayName": "fn-one", "sourceDetails": IMAGE},
    )
    assert answer.status_code == 501
    assert "CLOUD_RUN_CONTAINERS" in answer.json()["message"]


async def test_function_create_with_containers_on(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    app_id = await made_app(api)
    fn_id = await made_function(api, app_id, memoryInMBs=256)
    got = await api.send("GET", f"/20260325/functions/{fn_id}")
    assert got.json()["memoryInMBs"] == 256 and got.json()["timeoutInSeconds"] == 30
    listed = await api.send("GET", "/20260325/functions", query=f"applicationId={app_id}")
    assert [item["id"] for item in listed.json()] == [fn_id]
    bad = await api.send(
        "POST",
        "/20260325/functions",
        {
            "applicationId": app_id,
            "displayName": "fn-two",
            "sourceDetails": {"sourceType": "ARCHIVE"},
        },
    )
    assert bad.status_code == 501
    small = await api.send(
        "POST",
        "/20260325/functions",
        {
            "applicationId": app_id,
            "displayName": "fn-two",
            "sourceDetails": IMAGE,
            "memoryInMBs": 64,
        },
    )
    assert small.status_code == 400


async def test_function_update_and_delete(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    app_id = await made_app(api)
    fn_id = await made_function(api, app_id)
    updated = await api.send("PUT", f"/20260325/functions/{fn_id}", {"timeoutInSeconds": 60})
    assert updated.json()["timeoutInSeconds"] == 60
    removed = await api.send("DELETE", f"/20260325/functions/{fn_id}")
    assert removed.status_code == 202
    assert (await api.send("GET", f"/20260325/functions/{fn_id}")).status_code == 404


async def test_application_with_functions_cannot_be_deleted(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    app_id = await made_app(api)
    await made_function(api, app_id)
    answer = await api.send("DELETE", f"/20260325/applications/{app_id}")
    assert answer.status_code == 409


async def test_work_requests_are_done_and_cannot_be_cancelled(api: Api) -> None:
    app_id = await made_app(api)
    work_id = (await api.send("PUT", f"/20260325/applications/{app_id}", {"config": {}})).headers[
        "opc-work-request-id"
    ]
    got = await api.send("GET", f"/20260325/workRequests/{work_id}")
    assert got.json()["status"] == "SUCCEEDED"
    listed = await api.send("GET", "/20260325/workRequests", query=f"compartmentId={COMPARTMENT}")
    assert work_id in [item["id"] for item in listed.json()]
    assert (await api.send("DELETE", f"/20260325/workRequests/{work_id}")).status_code == 409
    assert (await api.send("GET", f"/20260325/workRequests/{work_id}/errors")).json() == []


async def test_runtimes_and_pre_built_lists_are_empty(api: Api) -> None:
    for path in (
        "/20260325/functionsRuntimes",
        "/20260325/pbfListings",
        "/20260325/pbfListings/triggers",
    ):
        assert (await api.send("GET", path)).json() == []
    assert (await api.send("GET", "/20260325/pbfListings/ocid1.pbf.oc1..x")).status_code == 404


async def test_unknown_path_and_wrong_method(api: Api) -> None:
    assert (await api.send("GET", "/20260325/nothing")).status_code == 404
    assert (await api.send("PATCH", "/20260325/applications")).status_code == 405


async def test_invoke_refuses_a_detached_call_and_a_bad_intent(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    fn_id = await made_function(api, await made_app(api))
    detached = await api.send(
        "POST",
        f"/20260325/functions/{fn_id}/actions/invoke",
        {"x": 1},
        headers={"fn-invoke-type": "detached"},
    )
    assert detached.status_code == 501
    intent = await api.send(
        "POST",
        f"/20260325/functions/{fn_id}/actions/invoke",
        {"x": 1},
        headers={"fn-intent": "other"},
    )
    assert intent.status_code == 400


class FakeDriver:
    """Stands in for the container driver: it records what would run, and runs nothing."""

    started: list[Any] = []
    removed: list[str] = []

    def __init__(self, settings: Any, client: Any = None) -> None:
        self.settings = settings

    async def run(self, spec: Any) -> Any:
        FakeDriver.started.append(spec)
        return type(
            "Started",
            (),
            {"id": "cid-1", "name": spec.name, "network": "n", "ports": dict(spec.ports)},
        )()

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        return None

    async def remove(self, ref: str) -> None:
        FakeDriver.removed.append(ref)

    async def aclose(self) -> None:
        return None


async def test_invoke_runs_the_image_and_removes_it(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    FakeDriver.started.clear()
    FakeDriver.removed.clear()
    monkeypatch.setattr(invoke, "ContainerDriver", FakeDriver)

    async def no_wait(port: int, wait_s: float) -> None:
        return None

    def fake_http(port: int, timeout: float) -> httpx.AsyncClient:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers["fn-invoke-type"] == "sync"
            return httpx.Response(
                200, content=b"pong:" + request.content, headers={"content-type": "text/plain"}
            )

        return httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url=f"http://127.0.0.1:{port}"
        )

    monkeypatch.setattr(invoke, "_wait_for_port", no_wait)
    monkeypatch.setattr(invoke, "http_client", fake_http)
    fn_id = await made_function(api, await made_app(api), "fn-one", config={"MODE": "test"})
    answer = await api.send("POST", f"/20260325/functions/{fn_id}/actions/invoke", {"x": 1})
    assert answer.status_code == 200
    assert answer.content.startswith(b"pong:")
    assert answer.headers["content-type"] == "text/plain"
    assert FakeDriver.started[0].env == {"MODE": "test"}
    assert FakeDriver.started[0].image == "registry.example/fn:1"
    assert FakeDriver.removed == ["cid-1"]


async def test_invoke_dry_run_does_not_start_a_container(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    FakeDriver.started.clear()
    monkeypatch.setattr(invoke, "ContainerDriver", FakeDriver)
    fn_id = await made_function(api, await made_app(api))
    answer = await api.send(
        "POST",
        f"/20260325/functions/{fn_id}/actions/invoke",
        {"x": 1},
        headers={"is-dry-run": "true"},
    )
    assert answer.status_code == 200
    assert FakeDriver.started == []


async def test_invoke_reports_a_container_that_will_not_start(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")

    class Broken(FakeDriver):
        async def run(self, spec: Any) -> Any:
            raise ContainerError("The image could not be found on this machine.")

    monkeypatch.setattr(invoke, "ContainerDriver", Broken)
    fn_id = await made_function(api, await made_app(api))
    answer = await api.send("POST", f"/20260325/functions/{fn_id}/actions/invoke", {"x": 1})
    assert answer.status_code == 503
    assert json.loads(answer.text)["message"].startswith("The function's container could not start")
