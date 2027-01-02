"""Oracle Functions over the server, for the limits, the filters of the lists, the move of an
application's functions, the refusals of a function's create and update, the invoke's answers when
the container or the wait fails, and the work requests that are not there. The signed client is the
one of test_compute_oracle_functions_api."""

import asyncio
import socket
import time

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.call import Refused
from app.cloud.compute import oracle_functions_invoke as invoke
from app.cloud.compute.tables_oracle_functions import OracleFunction, OracleFunctionApp

from .test_compute_oracle_functions_api import (  # noqa: F401
    COMPARTMENT,
    IMAGE,
    Api,
    FakeDriver,
    api,
    http,
    limited,
    made_app,
    made_function,
    on,
)

APPS = "/20260325/applications"
FUNCTIONS = "/20260325/functions"


@pytest.fixture(autouse=True)
def containers_on(on: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """A function runs a container, so the tests that make one need the containers switch on."""
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")


async def set_state(cloud: FastAPI, model: type, ocid: str, state: str) -> None:
    async with cloud.state.sessions.begin() as session:
        row = await session.get(model, ocid)
        assert row is not None
        row.lifecycle_state = state


async def test_the_container_client_is_the_local_one() -> None:
    client = invoke.http_client(8080, 5.0)
    try:
        assert str(client.base_url) == "http://127.0.0.1:8080"
    finally:
        await client.aclose()


async def test_an_application_limit_is_enforced(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORACLE_FUNCTIONS_MAX_APPS", "1")
    await made_app(api, "app-limit-1")
    full = await api.send(
        "POST", APPS, {"compartmentId": COMPARTMENT, "displayName": "app-limit-2"}
    )
    assert full.status_code == 409
    assert full.json()["code"] == "LimitExceeded"


async def test_a_function_limit_per_application_is_enforced(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORACLE_FUNCTIONS_MAX_PER_APP", "1")
    app_id = await made_app(api)
    await made_function(api, app_id, "fn-limit-1")
    full = await api.send(
        "POST",
        FUNCTIONS,
        {"applicationId": app_id, "displayName": "fn-limit-2", "sourceDetails": IMAGE},
    )
    assert full.status_code == 409


async def test_the_application_list_filters_by_name_id_and_state(
    cloud: FastAPI, http: httpx.AsyncClient, api: Api
) -> None:
    app_id = await made_app(api, "app-filter")
    query = f"compartmentId={COMPARTMENT}"
    by_name = await api.send("GET", APPS, query=f"{query}&displayName=app-filter")
    assert [item["id"] for item in by_name.json()] == [app_id]
    by_id = await api.send("GET", APPS, query=f"{query}&id={app_id}")
    assert [item["id"] for item in by_id.json()] == [app_id]
    active = await api.send("GET", APPS, query=f"{query}&lifecycleState=ACTIVE")
    assert [item["id"] for item in active.json()] == [app_id]
    assert (await api.send("DELETE", f"{APPS}/{app_id}")).status_code in (200, 202, 204)
    assert (await api.send("GET", APPS, query=query)).json() == []
    assert (await api.send("GET", APPS, query=f"{query}&lifecycleState=ACTIVE")).json() == []
    other_prefix = await limited(cloud, http)
    assert (await other_prefix.send("GET", APPS, query=query)).json() == []
    deleted = await api.send("GET", APPS, query=f"{query}&lifecycleState=DELETED")
    assert [item["id"] for item in deleted.json()] == [app_id]


async def test_moving_an_application_moves_its_functions(api: Api) -> None:
    app_id = await made_app(api)
    fn_id = await made_function(api, app_id)
    other = "ocid1.compartment.oc1..other"
    moved = await api.send(
        "POST", f"{APPS}/{app_id}/actions/changeCompartment", {"compartmentId": other}
    )
    assert moved.status_code in (200, 202)
    got = await api.send("GET", f"{FUNCTIONS}/{fn_id}")
    assert got.json()["compartmentId"] == other


async def test_a_function_create_is_refused_for_a_bad_app_an_inactive_app_or_a_name_outside(
    cloud: FastAPI, api: Api, http: httpx.AsyncClient
) -> None:
    not_text = await api.send(
        "POST", FUNCTIONS, {"applicationId": 5, "displayName": "fn-x", "sourceDetails": IMAGE}
    )
    assert not_text.status_code == 400
    app_id = await made_app(api, "fn-app")
    await set_state(cloud, OracleFunctionApp, app_id, "INACTIVE")
    inactive = await api.send(
        "POST", FUNCTIONS, {"applicationId": app_id, "displayName": "fn-x", "sourceDetails": IMAGE}
    )
    assert inactive.status_code == 409
    await set_state(cloud, OracleFunctionApp, app_id, "ACTIVE")
    keyed = await limited(cloud, http)
    denied = await keyed.send(
        "POST", FUNCTIONS, {"applicationId": app_id, "displayName": "other", "sourceDetails": IMAGE}
    )
    assert denied.status_code == 403


async def test_a_function_list_needs_an_application_and_filters_its_functions(
    cloud: FastAPI, http: httpx.AsyncClient, api: Api
) -> None:
    app_id = await made_app(api)
    fn_id = await made_function(api, app_id, "fn-filter")
    assert (await api.send("GET", FUNCTIONS)).status_code == 400
    query = f"applicationId={app_id}"
    assert [item["id"] for item in (await api.send("GET", FUNCTIONS, query=query)).json()] == [
        fn_id
    ]
    by_name = await api.send("GET", FUNCTIONS, query=f"{query}&displayName=fn-filter")
    assert [item["id"] for item in by_name.json()] == [fn_id]
    by_id = await api.send("GET", FUNCTIONS, query=f"{query}&id={fn_id}")
    assert [item["id"] for item in by_id.json()] == [fn_id]
    assert (await api.send("GET", FUNCTIONS, query=f"{query}&lifecycleState=ACTIVE")).json()[0][
        "id"
    ] == fn_id
    assert (await api.send("DELETE", f"{FUNCTIONS}/{fn_id}")).status_code in (200, 202, 204)
    assert (await api.send("GET", FUNCTIONS, query=query)).json() == []
    assert (await api.send("GET", FUNCTIONS, query=f"{query}&lifecycleState=ACTIVE")).json() == []
    gone = await api.send("GET", FUNCTIONS, query=f"{query}&lifecycleState=DELETED")
    assert [item["id"] for item in gone.json()] == [fn_id]


async def test_a_function_update_with_a_new_image_needs_containers(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    fn_id = await made_function(api, await made_app(api))
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "false")
    refused = await api.send("PUT", f"{FUNCTIONS}/{fn_id}", {"sourceDetails": IMAGE})
    assert refused.status_code == 501


async def test_an_invoke_refuses_an_unknown_type_an_inactive_function_and_a_large_input(
    cloud: FastAPI, api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    fn_id = await made_function(api, await made_app(api))
    path = f"{FUNCTIONS}/{fn_id}/actions/invoke"
    weird = await api.send("POST", path, {"x": 1}, headers={"fn-invoke-type": "weird"})
    assert weird.status_code == 400
    await set_state(cloud, OracleFunction, fn_id, "INACTIVE")
    inactive = await api.send("POST", path, {"x": 1})
    assert inactive.status_code == 409
    await set_state(cloud, OracleFunction, fn_id, "ACTIVE")
    big = await api.send("POST", path, "x" * (6 * 1024 * 1024))
    assert big.status_code == 413


async def test_an_invoke_passes_the_intent_and_answers_a_timeout_or_a_lost_container(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    FakeDriver.started.clear()
    FakeDriver.removed.clear()
    monkeypatch.setattr(invoke, "ContainerDriver", FakeDriver)
    seen: list[str] = []
    mode: dict[str, str | None] = {"fail": None}

    async def no_wait(port: int, deadline: float) -> None:
        return None

    def fake_http(port: int, timeout: float) -> httpx.AsyncClient:
        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers.get("fn-intent", ""))
            if mode["fail"] == "timeout":
                raise httpx.ReadTimeout("slow", request=request)
            if mode["fail"] == "starting":
                # Docker's port is open and the image is not listening yet: the call is reset once.
                mode["fail"] = None
                raise httpx.ReadError("reset", request=request)
            if mode["fail"] == "lost":
                raise httpx.ConnectError("gone", request=request)
            return httpx.Response(200, content=b"ok", headers={"content-type": "text/plain"})

        return httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url=f"http://127.0.0.1:{port}"
        )

    monkeypatch.setattr(invoke, "_wait_for_port", no_wait)
    monkeypatch.setattr(invoke, "POLL_S", 0.01)
    monkeypatch.setattr(invoke, "http_client", fake_http)
    fn_id = await made_function(api, await made_app(api))
    path = f"{FUNCTIONS}/{fn_id}/actions/invoke"
    ok = await api.send("POST", path, {"x": 1}, headers={"fn-intent": "cloudevent"})
    assert ok.status_code == 200
    assert seen == ["cloudevent"]
    mode["fail"] = "timeout"
    slow = await api.send("POST", path, {"x": 1})
    assert slow.status_code == 504
    mode["fail"] = "starting"
    starting = await api.send("POST", path, {"x": 1})
    assert (starting.status_code, starting.content) == (200, b"ok")
    monkeypatch.setenv("ORACLE_FUNCTIONS_START_WAIT_S", "1")
    mode["fail"] = "lost"
    lost = await api.send("POST", path, {"x": 1})
    assert lost.status_code == 502
    assert FakeDriver.removed == ["cid-1"] * 4


async def test_a_container_that_never_listens_is_a_503(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(invoke, "POLL_S", 0.01)
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    with pytest.raises(Refused) as refused:
        await invoke._wait_for_port(port, time.monotonic() + 0.05)
    assert refused.value.status == 503


async def test_a_container_that_listens_is_waited_for() -> None:
    server = await asyncio.start_server(lambda reader, writer: writer.close(), "127.0.0.1", 0)
    try:
        port = server.sockets[0].getsockname()[1]
        await invoke._wait_for_port(port, 1.0)
    finally:
        server.close()
        await server.wait_closed()


async def test_a_key_sees_only_the_functions_of_its_prefix(
    cloud: FastAPI, http: httpx.AsyncClient, api: Api
) -> None:
    app_id = await made_app(api, "fn-app")
    await made_function(api, app_id, "other")
    keyed = await limited(cloud, http)
    assert (await keyed.send("GET", FUNCTIONS, query=f"applicationId={app_id}")).json() == []


async def test_a_work_request_is_found_by_its_id_and_its_log_is_read(api: Api) -> None:
    app_id = await made_app(api)
    work = (await api.send("PUT", f"{APPS}/{app_id}", {"config": {}})).headers[
        "opc-work-request-id"
    ]
    logs = await api.send("GET", f"/20260325/workRequests/{work}/logs")
    assert (logs.status_code, logs.json()) == (200, [])
    assert (await api.send("GET", "/20260325/workRequests/ocid1.nope")).status_code == 404


async def test_a_list_page_token_that_is_not_ours_is_refused(api: Api) -> None:
    query = f"compartmentId={COMPARTMENT}&page=not-a-token"
    assert (await api.send("GET", APPS, query=query)).status_code == 400
