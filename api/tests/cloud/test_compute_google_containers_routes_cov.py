"""The Cloud Run door: which paths are claimed, which verbs answer, and the operations list.

The calls go through the app's routes with the fake driver from the containers tests. The list of
operations is the Cloud Run host's, so those calls name that host.
"""

import json
from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI

from app.cloud import keys
from app.cloud.call import Refused
from app.cloud.compute import google_containers_runtime as runtime
from app.cloud.containers import ContainerDriver, ContainerError, ContainerRefused
from tests.cloud.test_compute_google_containers_http import (
    BASE,
    IMAGE,
    RUN,
    FakeDriver,
    error_of,
    fake,
    http,
    make_service,
    self_signed,
    service,
)
from tests.cloud.test_compute_google_containers_units import csettings

RUN_HOST = {"host": "run.googleapis.com"}
# The real opener, kept before the fake driver replaces it for every test here.
REAL_OPEN_DRIVER = runtime.open_driver


@pytest.fixture(autouse=True)
def _fake_driver(fake: FakeDriver) -> FakeDriver:
    """Every call here runs against the fake driver, which nothing starts."""
    return fake


@pytest.fixture
async def plain_http(cloud: FastAPI, cloud_settings: Any) -> AsyncIterator[httpx.AsyncClient]:
    """A key with a secrets prefix and no Cloud Run prefix: it may use no Cloud Run name."""
    async with cloud.state.sessions.begin() as session:
        file = json.loads(await keys.make_google(session, cloud_settings, "app-"))
    token = self_signed(file, RUN)
    transport = httpx.ASGITransport(app=cloud)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test", headers={"authorization": f"Bearer {token}"}
    ) as client:
        yield client


async def _job(http: httpx.AsyncClient, name: str = "app-job") -> httpx.Response:
    body = {"template": {"template": {"containers": [{"image": IMAGE}]}}}
    return await http.post(f"{BASE}/jobs", params={"jobId": name}, json=body)


async def test_the_operations_list_shows_the_keys_own_operations_in_pages(
    http: httpx.AsyncClient,
) -> None:
    made = {(await make_service(http, f"app-{n}")).json()["name"] for n in ("a", "b", "c")}
    first = await http.get(f"{BASE}/operations", params={"pageSize": "2"}, headers=RUN_HOST)
    assert first.status_code == 200
    page_one = first.json()
    assert len(page_one["operations"]) == 2
    token = page_one["nextPageToken"]
    second = await http.get(
        f"{BASE}/operations", params={"pageSize": "2", "pageToken": token}, headers=RUN_HOST
    )
    page_two = second.json()
    assert "nextPageToken" not in page_two
    seen = {op["name"] for op in page_one["operations"] + page_two["operations"]}
    assert seen == made


async def test_a_key_with_no_cloud_run_prefix_lists_no_operations(
    http: httpx.AsyncClient, plain_http: httpx.AsyncClient
) -> None:
    assert (await make_service(http)).status_code == 200
    listed = await plain_http.get(f"{BASE}/operations", headers=RUN_HOST)
    assert listed.status_code == 200
    assert listed.json() == {"operations": []}


async def test_a_post_to_the_operations_list_is_not_found(http: httpx.AsyncClient) -> None:
    response = await http.post(f"{BASE}/operations", json={}, headers=RUN_HOST)
    assert response.status_code == 404


async def test_an_operation_cannot_be_patched(http: httpx.AsyncClient) -> None:
    op = (await make_service(http)).json()
    response = await http.patch(f"/v2/{op['name']}", json={})
    assert response.status_code == 404
    assert "No such call" in error_of(response)["message"]


async def test_a_project_name_with_a_space_is_refused_as_a_bad_request(
    http: httpx.AsyncClient,
) -> None:
    response = await http.get("/v2/projects/BAD%20NAME/locations/us-central1/services")
    assert response.status_code == 400
    assert "project is not a valid name" in error_of(response)["message"]


async def test_a_location_with_capitals_is_refused_as_a_bad_request(
    http: httpx.AsyncClient,
) -> None:
    response = await http.get("/v2/projects/p1/locations/US-Central1/services")
    assert response.status_code == 400
    assert "location is not a valid name" in error_of(response)["message"]


async def test_validate_only_calls_are_refused_as_not_built(http: httpx.AsyncClient) -> None:
    response = await http.post(
        f"{BASE}/services", params={"serviceId": "app-x", "validateOnly": "true"}, json=service()
    )
    assert response.status_code == 501
    assert "Validate-only" in error_of(response)["message"]


async def test_a_delete_of_the_collection_is_not_found(http: httpx.AsyncClient) -> None:
    response = await http.delete(f"{BASE}/services")
    assert response.status_code == 404


async def test_a_post_to_a_service_is_not_found(http: httpx.AsyncClient) -> None:
    assert (await make_service(http)).status_code == 200
    response = await http.post(f"{BASE}/services/app-web", json={})
    assert response.status_code == 404


async def test_a_run_verb_on_a_service_is_not_found(http: httpx.AsyncClient) -> None:
    assert (await make_service(http)).status_code == 200
    response = await http.post(f"{BASE}/services/app-web:run", json={})
    assert response.status_code == 404


async def test_a_job_has_no_revisions_and_its_executions_are_empty(
    http: httpx.AsyncClient,
) -> None:
    assert (await _job(http)).status_code == 200
    listed = await http.get(f"{BASE}/jobs/app-job/executions")
    assert listed.status_code == 200
    assert listed.json() == {"executions": []}


async def test_a_named_execution_of_a_job_is_not_found(http: httpx.AsyncClient) -> None:
    assert (await _job(http)).status_code == 200
    response = await http.get(f"{BASE}/jobs/app-job/executions/app-job-1")
    assert response.status_code == 404
    assert "execution was not found" in error_of(response)["message"]


async def test_a_job_is_read_with_no_serving_address(http: httpx.AsyncClient) -> None:
    assert (await _job(http)).status_code == 200
    got = (await http.get(f"{BASE}/jobs/app-job")).json()
    assert got["name"] == "projects/p1/locations/us-central1/jobs/app-job"
    assert "uri" not in got


async def test_a_revision_is_read_by_its_name(http: httpx.AsyncClient) -> None:
    assert (await make_service(http)).status_code == 200
    got = (await http.get(f"{BASE}/services/app-web")).json()
    revision = got["latestCreatedRevision"]
    found = await http.get(f"{BASE}/services/app-web/revisions/{revision}")
    assert found.status_code == 200
    assert found.json()["name"].endswith(f"/revisions/{revision}")
    assert found.json()["service"].endswith("/services/app-web")


async def test_a_revision_that_is_not_there_is_not_found(http: httpx.AsyncClient) -> None:
    assert (await make_service(http)).status_code == 200
    response = await http.get(f"{BASE}/services/app-web/revisions/app-web-nope")
    assert response.status_code == 404
    assert "revision was not found" in error_of(response)["message"]


async def test_a_revision_path_with_extra_parts_is_not_found(http: httpx.AsyncClient) -> None:
    assert (await make_service(http)).status_code == 200
    response = await http.get(f"{BASE}/services/app-web/revisions/app-web/extra")
    assert response.status_code == 404


async def test_a_revision_list_takes_no_post(http: httpx.AsyncClient) -> None:
    assert (await make_service(http)).status_code == 200
    response = await http.post(f"{BASE}/services/app-web/revisions", json={})
    assert response.status_code == 404


async def test_a_revision_takes_no_put(http: httpx.AsyncClient) -> None:
    assert (await make_service(http)).status_code == 200
    revision = (await http.get(f"{BASE}/services/app-web")).json()["latestCreatedRevision"]
    response = await http.put(f"{BASE}/services/app-web/revisions/{revision}", json={})
    assert response.status_code == 404


async def test_an_operation_can_be_waited_on_by_post_and_read_back(
    http: httpx.AsyncClient,
) -> None:
    op = (await make_service(http)).json()
    waited = await http.post(f"/v2/{op['name']}:wait", json={})
    assert waited.status_code == 200
    assert waited.json()["name"] == op["name"]


async def test_a_revision_of_a_worker_pool_that_is_not_there_is_not_found(
    http: httpx.AsyncClient,
) -> None:
    response = await http.get(f"{BASE}/workerPools/app-pool/revisions/x")
    assert response.status_code == 404


async def test_a_driver_refusal_is_a_failed_precondition_with_its_sentence() -> None:
    with pytest.raises(Refused) as refused, runtime.driver_errors():
        raise ContainerRefused("No room is left on this machine.")
    assert refused.value.status == 400
    assert refused.value.code == "FAILED_PRECONDITION"
    assert refused.value.message == "No room is left on this machine."


async def test_a_driver_failure_is_unavailable_with_its_sentence() -> None:
    with pytest.raises(Refused) as refused, runtime.driver_errors():
        raise ContainerError("The container engine did not answer.")
    assert refused.value.status == 503
    assert refused.value.code == "UNAVAILABLE"
    assert refused.value.message == "The container engine did not answer."


async def test_open_driver_closes_the_driver_even_when_the_call_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed: list[bool] = []

    async def aclose(self: object) -> None:
        closed.append(True)

    monkeypatch.setattr(runtime.ContainerDriver, "aclose", aclose)
    with pytest.raises(RuntimeError):
        async with REAL_OPEN_DRIVER(csettings()) as driver:
            assert isinstance(driver, runtime.ContainerDriver)
            raise RuntimeError("the call failed")
    assert closed == [True]


class _Recorder:
    """Records the driver calls a stop makes."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        self.calls.append(("stop", ref))

    async def remove(self, ref: str) -> None:
        self.calls.append(("rm", ref))

    async def volume_remove(self, name: str) -> None:
        self.calls.append(("volume_rm", name))


async def test_a_revision_with_no_container_only_loses_its_folders() -> None:
    recorder = _Recorder()
    await runtime.stop(cast(ContainerDriver, recorder), "", ["app-web-1-v0"])
    assert recorder.calls == [("volume_rm", "app-web-1-v0")]


async def test_a_revision_with_a_container_stops_it_then_removes_it_and_its_folders() -> None:
    recorder = _Recorder()
    await runtime.stop(cast(ContainerDriver, recorder), "cid-1", ["app-web-1-v0"])
    assert recorder.calls == [("stop", "cid-1"), ("rm", "cid-1"), ("volume_rm", "app-web-1-v0")]


async def test_an_unknown_verb_on_an_operation_is_not_found(http: httpx.AsyncClient) -> None:
    op = (await make_service(http)).json()
    response = await http.post(f"/v2/{op['name']}:bogus", json={})
    assert response.status_code == 404


# The fixtures above are used by pytest through their names, which the tests take as arguments.
__all__ = ["fake", "http"]
