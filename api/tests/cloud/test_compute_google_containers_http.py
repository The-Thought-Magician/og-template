"""Cloud Run containers through the app's routes: services, worker pools, jobs, revisions and
operations.

A fake driver stands where the container driver would run, so nothing starts. The key is made in the
test, with the prefix `app-`, and each refusal has a call that shows it.
"""

import base64
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import FastAPI

from app.cloud import keys
from app.cloud.compute import google_containers_resources as resources
from app.cloud.compute import google_containers_runtime as runtime
from app.cloud.containers import Started

RUN = "https://run.googleapis.com/"
BASE = "/v2/projects/p1/locations/us-central1"
IMAGE = "docker.io/library/nginx:1.27"


class FakeDriver:
    """Records the calls. Each container's ID is its name with a prefix, so a stop can be read
    back."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.graces: dict[str, int] = {}

    async def image_pull(self, ref: str) -> None:
        self.calls.append(("pull", ref))

    async def volume_create(self, name: str, size_mb: int) -> None:
        self.calls.append(("volume", name, size_mb))

    async def volume_remove(self, name: str) -> None:
        self.calls.append(("volume_rm", name))

    async def run(self, spec: Any) -> Started:
        self.calls.append(("run", spec.name, dict(spec.ports)))
        return Started(id=f"cid-{spec.name}", name=spec.name, network="net", ports=dict(spec.ports))

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        self.calls.append(("stop", ref))
        self.graces[ref] = grace_s

    async def remove(self, ref: str) -> None:
        self.calls.append(("rm", ref))


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def self_signed(file: dict[str, Any], audience: str) -> str:
    """A self-signed token of the service account key, as the Google client makes it."""
    private = serialization.load_pem_private_key(file["private_key"].encode(), None)
    assert isinstance(private, rsa.RSAPrivateKey)
    email = file["client_email"]
    head = {"alg": "RS256", "kid": file["private_key_id"], "typ": "JWT"}
    when = int(datetime.now(UTC).timestamp())
    claims = {"iss": email, "sub": email, "aud": audience, "iat": when, "exp": when + 600}
    data = ".".join(_b64(json.dumps(part).encode()) for part in (head, claims))
    signature = private.sign(data.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{data}.{_b64(signature)}"


@pytest.fixture(autouse=True)
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeDriver:
    """Every test here runs against the fake: the real driver is never reached."""
    driver = FakeDriver()

    @asynccontextmanager
    async def opened(containers: Any) -> AsyncIterator[FakeDriver]:
        yield driver

    monkeypatch.setattr(runtime, "open_driver", opened)
    monkeypatch.setattr(resources, "open_driver", opened)
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    monkeypatch.setenv("GOOGLE_CONTAINERS_ENABLED", "true")
    monkeypatch.setenv("GOOGLE_CONTAINERS_IMAGES", '["docker.io/library/"]')
    return driver


@pytest.fixture
async def http(cloud: FastAPI, cloud_settings: Any) -> AsyncIterator[httpx.AsyncClient]:
    async with cloud.state.sessions.begin() as session:
        file = json.loads(await keys.make_google(session, cloud_settings, "app-", cloudrun="app-"))
    token = self_signed(file, RUN)
    transport = httpx.ASGITransport(app=cloud)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test", headers={"authorization": f"Bearer {token}"}
    ) as client:
        yield client


def service(image: str = IMAGE, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"template": {"containers": [{"image": image}]}}
    body.update(extra)
    return body


async def make_service(
    http: httpx.AsyncClient, name: str = "app-web", image: str = IMAGE
) -> httpx.Response:
    return await http.post(f"{BASE}/services", params={"serviceId": name}, json=service(image))


def error_of(response: httpx.Response) -> dict[str, Any]:
    return response.json()["error"]


async def test_creates_are_refused_while_containers_are_off(
    http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLOUD_RUN_CONTAINERS", raising=False)
    monkeypatch.delenv("GOOGLE_CONTAINERS_ENABLED", raising=False)
    response = await make_service(http)
    assert response.status_code == 400
    assert error_of(response)["status"] == "FAILED_PRECONDITION"
    assert "CLOUD_RUN_CONTAINERS" in error_of(response)["message"]


async def test_a_service_starts_its_first_revision_and_is_read_back(
    http: httpx.AsyncClient, fake: FakeDriver
) -> None:
    response = await make_service(http)
    assert response.status_code == 200
    assert response.json()["done"] is True
    assert ("pull", IMAGE) in fake.calls
    assert any(call[0] == "run" and call[2] == {8080: 20000} for call in fake.calls)
    got = (await http.get(f"{BASE}/services/app-web")).json()
    assert got["uri"] == "http://127.0.0.1:20000"
    assert got["name"] == "projects/p1/locations/us-central1/services/app-web"


async def test_a_name_outside_the_key_prefix_is_refused_for_writes(
    http: httpx.AsyncClient, fake: FakeDriver
) -> None:
    response = await make_service(http, name="web")
    assert response.status_code == 403
    assert fake.calls == []


async def test_an_image_outside_the_allowed_prefixes_is_refused(
    http: httpx.AsyncClient, fake: FakeDriver
) -> None:
    response = await make_service(http, image="quay.io/other/app:1")
    assert response.status_code == 400
    assert fake.calls == []


async def test_a_second_create_with_the_same_name_is_a_conflict(http: httpx.AsyncClient) -> None:
    assert (await make_service(http)).status_code == 200
    second = await make_service(http)
    assert second.status_code == 409
    assert error_of(second)["status"] == "ALREADY_EXISTS"


async def test_an_unknown_field_is_refused(http: httpx.AsyncClient) -> None:
    response = await http.post(
        f"{BASE}/services", params={"serviceId": "app-x"}, json=service(bogus=1)
    )
    assert response.status_code == 400


async def test_a_feature_that_cannot_run_is_refused_with_its_sentence(
    http: httpx.AsyncClient,
) -> None:
    body = service()
    body["template"]["serviceAccount"] = "svc@example"
    response = await http.post(f"{BASE}/services", params={"serviceId": "app-x"}, json=body)
    assert response.status_code == 501
    assert "service accounts" in error_of(response)["message"].lower()


async def test_a_template_change_starts_a_new_revision_and_stops_the_old(
    http: httpx.AsyncClient, fake: FakeDriver
) -> None:
    assert (await make_service(http)).status_code == 200
    response = await http.patch(
        f"{BASE}/services/app-web", json=service("docker.io/library/nginx:1.28")
    )
    assert response.status_code == 200
    assert any(call[0] == "stop" and call[1].endswith("-1") for call in fake.calls)
    assert any(call[0] == "run" and call[2] == {8080: 20001} for call in fake.calls)
    got = (await http.get(f"{BASE}/services/app-web")).json()
    assert got["uri"] == "http://127.0.0.1:20001"


async def test_revisions_are_listed_and_the_serving_one_cannot_be_deleted(
    http: httpx.AsyncClient,
) -> None:
    assert (await make_service(http)).status_code == 200
    await http.patch(f"{BASE}/services/app-web", json=service("docker.io/library/nginx:1.28"))
    listed = (await http.get(f"{BASE}/services/app-web/revisions")).json()["revisions"]
    assert len(listed) == 2
    serving = (await http.get(f"{BASE}/services/app-web")).json()["latestReadyRevision"]
    refused = await http.delete(f"{BASE}/services/app-web/revisions/{serving.rsplit('/', 1)[-1]}")
    assert refused.status_code == 400
    old = [r for r in listed if r["name"].rsplit("/", 1)[-1] != serving.rsplit("/", 1)[-1]][0]
    removed = await http.delete(
        f"{BASE}/services/app-web/revisions/{old['name'].rsplit('/', 1)[-1]}"
    )
    assert removed.status_code == 200


async def test_deleting_a_service_stops_its_containers_and_it_is_gone(
    http: httpx.AsyncClient, fake: FakeDriver
) -> None:
    assert (await make_service(http)).status_code == 200
    response = await http.delete(f"{BASE}/services/app-web")
    assert response.status_code == 200
    assert any(call[0] == "rm" for call in fake.calls)
    assert (await http.get(f"{BASE}/services/app-web")).status_code == 404


async def test_a_list_shows_only_names_with_the_prefix(http: httpx.AsyncClient) -> None:
    assert (await make_service(http, "app-one")).status_code == 200
    listed = (await http.get(f"{BASE}/services")).json()["services"]
    assert [item["name"].rsplit("/", 1)[-1] for item in listed] == ["app-one"]


async def test_an_operation_is_read_back_by_its_name(http: httpx.AsyncClient) -> None:
    op = (await make_service(http)).json()
    got = await http.get(f"/v2/{op['name']}")
    assert got.status_code == 200
    assert got.json()["done"] is True


async def test_a_worker_pool_has_no_url(http: httpx.AsyncClient) -> None:
    response = await http.post(
        f"{BASE}/workerPools", params={"workerPoolId": "app-pool"}, json=service()
    )
    assert response.status_code == 200
    assert "uri" not in (await http.get(f"{BASE}/workerPools/app-pool")).json()


async def test_a_job_is_kept_and_its_run_is_refused(http: httpx.AsyncClient) -> None:
    body = {"template": {"template": {"containers": [{"image": IMAGE}]}}}
    assert (
        await http.post(f"{BASE}/jobs", params={"jobId": "app-job"}, json=body)
    ).status_code == 200
    run = await http.post(f"{BASE}/jobs/app-job:run", json={})
    assert run.status_code == 501
    assert "exit codes" in error_of(run)["message"]


async def test_iam_verbs_are_refused(http: httpx.AsyncClient) -> None:
    response = await http.post(f"{BASE}/services/app-web:setIamPolicy", json={})
    assert response.status_code == 501


async def test_instances_and_source_builds_are_refused(http: httpx.AsyncClient) -> None:
    assert (await http.get(f"{BASE}/instances")).status_code == 501
    assert (await http.post(f"{BASE}/builds:submit", json={})).status_code == 501
    assert (await http.post(f"{BASE}:uploadSource", json={})).status_code == 501


async def test_a_path_that_names_nothing_in_cloud_run_is_not_found(http: httpx.AsyncClient) -> None:
    assert (await make_service(http)).status_code == 200
    assert (await http.get(f"{BASE}/services/app-web/bogus")).status_code == 404


async def test_an_operation_is_cancelled_with_a_refusal_and_deleted(
    http: httpx.AsyncClient, fake: FakeDriver
) -> None:
    first = (await make_service(http, "app-one")).json()
    second = (await make_service(http, "app-two")).json()
    cancel = await http.post(f"/v2/{first['name']}:cancel")
    assert cancel.status_code == 400
    assert "nothing to cancel" in error_of(cancel)["message"]
    assert (await http.delete(f"/v2/{second['name']}")).status_code == 200
    assert (await http.get(f"/v2/{second['name']}")).status_code == 404
