"""Services, worker pools and jobs of Cloud Run through the door: the limits, the listing pages, the
changes that keep or start a revision, the refusals of an etag or a traffic split, and the saves
that fail.

The fake driver from the containers tests records what would have run. A save that fails is a real
failure of the session's next flush, so the container it started must be stopped again.
"""

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import keys
from app.cloud.compute.tables_google_containers import CloudRunRevision
from app.cloud.containers import ContainerError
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
from tests.cloud.test_compute_google_containers_routes_cov import plain_http

OTHER_IMAGE = "docker.io/library/nginx:1.28"


@pytest.fixture(autouse=True)
def _fake_driver(fake: FakeDriver) -> FakeDriver:
    """Every call here runs against the fake driver, which nothing starts."""
    return fake


@pytest.fixture
def save_fails(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """Makes the next explicit save of the session fail, once, when armed."""
    state = {"armed": False}
    real_flush: Callable[..., Any] = AsyncSession.flush

    async def flush(self: AsyncSession, objects: Any = None) -> None:
        if state["armed"]:
            state["armed"] = False
            raise RuntimeError("the save was refused")
        await real_flush(self, objects)

    monkeypatch.setattr(AsyncSession, "flush", flush)
    return state


def _stops(fake: FakeDriver) -> list[str]:
    return [call[1] for call in fake.calls if call[0] == "stop"]


async def _latest(http: httpx.AsyncClient, name: str = "app-web") -> str:
    got = (await http.get(f"{BASE}/services/{name}")).json()
    return str(got["latestCreatedRevision"])


async def test_a_service_over_the_resource_cap_is_refused_as_exhausted(
    http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOOGLE_CONTAINERS_MAX_RESOURCES", "1")
    assert (await make_service(http, "app-one")).status_code == 200
    response = await make_service(http, "app-two")
    assert response.status_code == 429
    assert error_of(response)["status"] == "RESOURCE_EXHAUSTED"


async def test_a_key_with_no_cloud_run_prefix_lists_no_services(
    http: httpx.AsyncClient, plain_http: httpx.AsyncClient
) -> None:
    assert (await make_service(http)).status_code == 200
    listed = await plain_http.get(f"{BASE}/services")
    assert listed.status_code == 200
    assert listed.json() == {"services": []}


async def test_a_service_list_pages_with_the_last_name_as_the_token(
    http: httpx.AsyncClient,
) -> None:
    for name in ("app-a", "app-b", "app-c"):
        assert (await make_service(http, name)).status_code == 200
    first = (await http.get(f"{BASE}/services", params={"pageSize": "2"})).json()
    assert [s["name"].rsplit("/", 1)[-1] for s in first["services"]] == ["app-a", "app-b"]
    assert first["nextPageToken"] == "app-b"
    rest = (await http.get(f"{BASE}/services", params={"pageToken": "app-b"})).json()
    assert [s["name"].rsplit("/", 1)[-1] for s in rest["services"]] == ["app-c"]
    assert "nextPageToken" not in rest


async def test_a_change_that_names_only_labels_keeps_the_template_and_its_revision(
    http: httpx.AsyncClient, fake: FakeDriver
) -> None:
    assert (await make_service(http)).status_code == 200
    before = await _latest(http)
    calls = len(fake.calls)
    response = await http.patch(
        f"{BASE}/services/app-web",
        params={"updateMask": "labels"},
        json={"labels": {"team": "ops"}},
    )
    assert response.status_code == 200
    assert response.json()["response"]["labels"] == {"team": "ops"}
    assert await _latest(http) == before
    assert len(fake.calls) == calls


async def test_a_masked_field_missing_from_the_body_is_removed(http: httpx.AsyncClient) -> None:
    assert (await make_service(http)).status_code == 200
    await http.patch(
        f"{BASE}/services/app-web", params={"updateMask": "labels"}, json={"labels": {"a": "1"}}
    )
    response = await http.patch(
        f"{BASE}/services/app-web", params={"updateMask": "labels"}, json={}
    )
    assert response.status_code == 200
    assert "labels" not in response.json()["response"]


async def test_a_mask_that_names_a_field_outside_the_kind_is_refused(
    http: httpx.AsyncClient,
) -> None:
    assert (await make_service(http)).status_code == 200
    response = await http.patch(
        f"{BASE}/services/app-web", params={"updateMask": "bogus"}, json={"bogus": 1}
    )
    assert response.status_code == 400
    assert "cannot change here: bogus" in error_of(response)["message"]


async def test_a_change_with_a_stale_etag_is_aborted(http: httpx.AsyncClient) -> None:
    assert (await make_service(http)).status_code == 200
    response = await http.patch(
        f"{BASE}/services/app-web", json={**service(), "etag": "not-the-tag"}
    )
    assert response.status_code == 409
    assert error_of(response)["status"] == "ABORTED"


async def test_a_change_to_a_missing_service_is_not_found_unless_it_may_create(
    http: httpx.AsyncClient,
) -> None:
    missing = await http.patch(f"{BASE}/services/app-new", json=service())
    assert missing.status_code == 404
    created = await http.patch(
        f"{BASE}/services/app-new", params={"allowMissing": "true"}, json=service()
    )
    assert created.status_code == 200
    assert (await http.get(f"{BASE}/services/app-new")).status_code == 200


async def test_a_traffic_split_to_another_revision_is_refused_while_the_template_is_the_same(
    http: httpx.AsyncClient,
) -> None:
    assert (await make_service(http)).status_code == 200
    body = {
        **service(),
        "traffic": [
            {"type": "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION", "revision": "app-web-other"}
        ],
    }
    response = await http.patch(f"{BASE}/services/app-web", json=body)
    assert response.status_code == 400
    assert "Only the latest revision runs here" in error_of(response)["message"]


async def test_a_new_revision_with_a_name_already_in_use_is_a_conflict(
    http: httpx.AsyncClient,
) -> None:
    assert (await make_service(http)).status_code == 200
    taken = await _latest(http)
    body = service(OTHER_IMAGE)
    body["template"]["revision"] = taken
    response = await http.patch(f"{BASE}/services/app-web", json=body)
    assert response.status_code == 409
    assert error_of(response)["status"] == "ALREADY_EXISTS"


async def test_a_new_revision_past_the_revision_cap_is_refused_as_exhausted(
    http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOOGLE_CONTAINERS_MAX_REVISIONS", "1")
    assert (await make_service(http)).status_code == 200
    response = await http.patch(f"{BASE}/services/app-web", json=service(OTHER_IMAGE))
    assert response.status_code == 429
    assert error_of(response)["status"] == "RESOURCE_EXHAUSTED"


async def test_a_worker_pool_change_starts_a_revision_and_stops_the_old_one(
    http: httpx.AsyncClient, fake: FakeDriver
) -> None:
    pool = {"template": {"containers": [{"image": IMAGE}]}}
    created = await http.post(f"{BASE}/workerPools", params={"workerPoolId": "app-pool"}, json=pool)
    assert created.status_code == 200
    pool["template"]["containers"] = [{"image": OTHER_IMAGE}]
    changed = await http.patch(f"{BASE}/workerPools/app-pool", json=pool)
    assert changed.status_code == 200
    assert any(name.endswith("-1") for name in _stops(fake))
    assert "uri" not in changed.json()["response"]
    revisions = (await http.get(f"{BASE}/workerPools/app-pool/revisions")).json()["revisions"]
    assert len(revisions) == 2
    one = await http.get(
        f"{BASE}/workerPools/app-pool/revisions/{revisions[0]['name'].rsplit('/', 1)[-1]}"
    )
    assert "service" not in one.json()


async def test_a_change_that_forces_a_revision_starts_one_with_the_same_template(
    http: httpx.AsyncClient, fake: FakeDriver
) -> None:
    assert (await make_service(http)).status_code == 200
    before = await _latest(http)
    response = await http.patch(
        f"{BASE}/services/app-web", params={"forceNewRevision": "true"}, json=service()
    )
    assert response.status_code == 200
    assert await _latest(http) != before
    assert any(c[0] == "run" and c[1].endswith("-2") for c in fake.calls)


async def test_a_job_can_be_changed_without_a_revision(http: httpx.AsyncClient) -> None:
    body: dict[str, Any] = {"template": {"template": {"containers": [{"image": IMAGE}]}}}
    assert (
        await http.post(f"{BASE}/jobs", params={"jobId": "app-job"}, json=body)
    ).status_code == 200
    body["labels"] = {"team": "ops"}
    changed = await http.patch(f"{BASE}/jobs/app-job", json=body)
    assert changed.status_code == 200
    assert changed.json()["response"]["labels"] == {"team": "ops"}


async def test_a_service_whose_rows_cannot_be_saved_has_its_new_container_stopped(
    http: httpx.AsyncClient, fake: FakeDriver, save_fails: dict[str, bool]
) -> None:
    save_fails["armed"] = True
    response = await make_service(http)
    assert response.status_code == 500
    assert [c[0] for c in fake.calls if c[0] in ("stop", "rm")] == ["stop", "rm"]


async def test_a_change_whose_rows_cannot_be_saved_stops_the_new_container(
    http: httpx.AsyncClient, fake: FakeDriver, save_fails: dict[str, bool]
) -> None:
    assert (await make_service(http)).status_code == 200
    save_fails["armed"] = True
    response = await http.patch(f"{BASE}/services/app-web", json=service(OTHER_IMAGE))
    assert response.status_code == 500
    stopped = [name for name in _stops(fake) if name.endswith("-2")]
    assert len(stopped) == 1


async def test_a_failed_stop_during_the_undo_keeps_the_save_error(
    http: httpx.AsyncClient, save_fails: dict[str, bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stop_fails(self: FakeDriver, ref: str, grace_s: int = 10) -> None:
        raise ContainerError("The container engine did not answer.")

    monkeypatch.setattr(FakeDriver, "stop", stop_fails)
    save_fails["armed"] = True
    response = await make_service(http)
    assert response.status_code == 500


async def test_a_delete_of_a_missing_service_is_not_found(http: httpx.AsyncClient) -> None:
    response = await http.delete(f"{BASE}/services/app-gone")
    assert response.status_code == 404


async def test_a_delete_with_a_stale_etag_is_aborted(http: httpx.AsyncClient) -> None:
    assert (await make_service(http)).status_code == 200
    response = await http.delete(f"{BASE}/services/app-web", params={"etag": "stale"})
    assert response.status_code == 409
    assert error_of(response)["status"] == "ABORTED"


async def test_a_job_with_no_revisions_is_deleted_without_stopping_anything(
    http: httpx.AsyncClient, fake: FakeDriver
) -> None:
    body = {"template": {"template": {"containers": [{"image": IMAGE}]}}}
    await http.post(f"{BASE}/jobs", params={"jobId": "app-job"}, json=body)
    deleted = await http.delete(f"{BASE}/jobs/app-job")
    assert deleted.status_code == 200
    assert _stops(fake) == []


async def test_deleting_a_service_stops_only_the_revision_that_runs(
    http: httpx.AsyncClient, fake: FakeDriver
) -> None:
    assert (await make_service(http)).status_code == 200
    assert (
        await http.patch(f"{BASE}/services/app-web", json=service(OTHER_IMAGE))
    ).status_code == 200
    before = len(fake.calls)
    assert (await http.delete(f"{BASE}/services/app-web")).status_code == 200
    later = [c for c in fake.calls[before:] if c[0] == "stop"]
    assert len(later) == 1
    assert later[0][1].endswith("-2")


async def test_a_revision_delete_of_a_missing_service_is_not_found(http: httpx.AsyncClient) -> None:
    response = await http.delete(f"{BASE}/services/app-gone/revisions/app-gone-1")
    assert response.status_code == 404


async def test_a_revision_delete_of_a_missing_revision_is_not_found(
    http: httpx.AsyncClient,
) -> None:
    assert (await make_service(http)).status_code == 200
    response = await http.delete(f"{BASE}/services/app-web/revisions/app-web-nope")
    assert response.status_code == 404


async def test_a_change_whose_rows_cannot_be_saved_leaves_the_old_revision_running(
    http: httpx.AsyncClient, fake: FakeDriver, save_fails: dict[str, bool]
) -> None:
    """The old container is stopped only once the new revision is saved, so a failed save leaves
    the old one running, as the record says."""
    assert (await make_service(http)).status_code == 200
    save_fails["armed"] = True
    response = await http.patch(f"{BASE}/services/app-web", json=service(OTHER_IMAGE))
    assert response.status_code == 500
    assert not any(name.endswith("-1") for name in _stops(fake))
    got = (await http.get(f"{BASE}/services/app-web")).json()
    assert got["uri"] == "http://127.0.0.1:20000"


async def test_a_revision_still_marked_running_is_stopped_before_it_is_deleted(
    http: httpx.AsyncClient, fake: FakeDriver, cloud: FastAPI
) -> None:
    """A save that fails after the old containers stop can leave a mark that says they run. Deleting
    such a revision stops its container first."""
    assert (await make_service(http)).status_code == 200
    first = await _latest(http)
    assert (
        await http.patch(f"{BASE}/services/app-web", json=service(OTHER_IMAGE))
    ).status_code == 200
    async with cloud.state.sessions.begin() as session:
        old = await session.scalar(
            select(CloudRunRevision).where(CloudRunRevision.revision_id == first)
        )
        assert old is not None
        old.running = True
        old.container = "cid-old"
    response = await http.delete(f"{BASE}/services/app-web/revisions/{first}")
    assert response.status_code == 200
    assert ("stop", "cid-old") in fake.calls


async def test_a_revision_stop_answers_inside_the_client_delete_limit(
    http: httpx.AsyncClient, fake: FakeDriver, cloud: FastAPI
) -> None:
    """The official client gives a delete 10 seconds, and a container that ignores SIGTERM holds
    the answer for its whole grace period, so a stop on delete is short."""
    assert (await make_service(http)).status_code == 200
    first = await _latest(http)
    assert (
        await http.patch(f"{BASE}/services/app-web", json=service(OTHER_IMAGE))
    ).status_code == 200
    async with cloud.state.sessions.begin() as session:
        old = await session.scalar(
            select(CloudRunRevision).where(CloudRunRevision.revision_id == first)
        )
        assert old is not None
        old.running = True
        old.container = "cid-old"
    assert (await http.delete(f"{BASE}/services/app-web/revisions/{first}")).status_code == 200
    assert fake.graces["cid-old"] <= 5


async def test_a_finished_create_names_the_service_type_in_its_response(
    http: httpx.AsyncClient,
) -> None:
    """The operation's response is a protobuf Any, and the official client reads its @type."""
    response = await make_service(http)
    assert response.status_code == 200
    assert response.json()["response"]["@type"] == "type.googleapis.com/google.cloud.run.v2.Service"


async def test_a_finished_revision_delete_names_the_revision_type_in_its_response(
    http: httpx.AsyncClient,
) -> None:
    """Deleting a revision answers with a Revision, so the operation's @type says Revision."""
    assert (await make_service(http)).status_code == 200
    first = await _latest(http)
    assert (
        await http.patch(f"{BASE}/services/app-web", json=service(OTHER_IMAGE))
    ).status_code == 200
    response = await http.delete(f"{BASE}/services/app-web/revisions/{first}")
    assert response.status_code == 200
    assert (
        response.json()["response"]["@type"] == "type.googleapis.com/google.cloud.run.v2.Revision"
    )


async def _every_name_client(cloud: FastAPI, cloud_settings: Any) -> httpx.AsyncClient:
    """A key made with an empty Cloud Run prefix, which may use every name."""
    async with cloud.state.sessions.begin() as session:
        file = json.loads(await keys.make_google(session, cloud_settings, "app-", cloudrun=""))
    token = self_signed(file, RUN)
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cloud),
        base_url="http://test",
        headers={"authorization": f"Bearer {token}"},
    )


async def test_a_key_with_an_empty_prefix_lists_the_services_it_made(
    cloud: FastAPI, cloud_settings: Any
) -> None:
    """An empty prefix matches every name, so the list of that key shows the services it made."""
    async with await _every_name_client(cloud, cloud_settings) as every:
        assert (await make_service(every, "any-web")).status_code == 200
        listed = (await every.get(f"{BASE}/services")).json()["services"]
    assert [item["name"].rsplit("/", 1)[-1] for item in listed] == ["any-web"]


async def test_a_key_with_an_empty_prefix_reads_back_the_operation_it_made(
    cloud: FastAPI, cloud_settings: Any
) -> None:
    """The operation of a create is owned by the key that made it, so that key reads it back."""
    async with await _every_name_client(cloud, cloud_settings) as every:
        op = (await make_service(every, "any-web")).json()
        got = await every.get(f"/v2/{op['name']}")
    assert got.status_code == 200
    assert got.json()["done"] is True


# The fixtures above are used by pytest through their names, which the tests take as arguments.
__all__ = ["fake", "http", "plain_http"]
