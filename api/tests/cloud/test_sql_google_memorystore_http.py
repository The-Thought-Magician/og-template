"""Memorystore over HTTP, in process, on the test database: instances, operations and locations.

The container driver is a fake that records calls, so no Docker is touched. Two writers run at once
where a race could show: two creates of one name, and two creates past the instance limit. The
locations and operation-list calls share their paths with Secret Manager; their tests need the
server's fall-through to be applied.
"""

import asyncio
import json
import re
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI

from app.cloud.keys import make_google
from app.cloud.sql import google_engine as engine
from app.cloud.sql import settings_google
from app.config import Settings

from .secrets_support import jwt

API = "https://redis.googleapis.com/"
# The Host of a Memorystore client: the name Memorystore has at googleapis.com. Its shared
# addresses (the locations and their operations) are Secret Manager's for any other Host.
HOST = "redis.localhost"
BASE = "/v1/projects/p"
LOCATION = "us-central1"
OPERATION = re.compile(rf"projects/p/locations/{LOCATION}/operations/operation-[0-9a-f]{{32}}")
CREATE_BODY = {"engineVersion": "VALKEY_8_0", "nodeType": "CUSTOM_MICRO"}


class FakeDriver:
    """Answers like the container driver and records each call."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def run(self, spec: Any) -> engine.box.Started:
        self.calls.append(f"run {spec.name}")
        return engine.box.Started(id=f"id-{spec.name}", name=spec.name, network="net", ports={})

    async def start(self, container: str) -> None:
        self.calls.append(f"start {container}")

    async def stop(self, container: str) -> None:
        self.calls.append(f"stop {container}")

    async def remove(self, container: str) -> None:
        self.calls.append(f"remove {container}")

    async def execute(
        self, container: str, argv: list[str], env: dict[str, str] | None = None
    ) -> engine.box.ExecResult:
        return engine.box.ExecResult(0, "PONG")

    async def volume_create(self, name: str, size_mb: int) -> None:
        self.calls.append(f"volume_create {name}")

    async def volume_remove(self, name: str) -> None:
        self.calls.append(f"volume_remove {name}")


class Client:
    """Sends REST calls with a bearer token made from a service account key, as the SDK does."""

    def __init__(self, http: httpx.AsyncClient, key: dict[str, Any]) -> None:
        self.http = http
        self.key = key
        private = serialization.load_pem_private_key(key["private_key"].encode(), None)
        assert isinstance(private, rsa.RSAPrivateKey)
        self.private = private
        self.token = self.sign()

    def sign(self) -> str:
        now = datetime.now(UTC)
        email = self.key["client_email"]
        header = {"alg": "RS256", "typ": "JWT", "kid": self.key["private_key_id"]}
        claims = {
            "iss": email,
            "sub": email,
            "aud": API,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=30)).timestamp()),
        }
        return jwt(self.private, header, claims)

    async def call(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str] | None = None,
        body: object = None,
    ) -> httpx.Response:
        headers = {"authorization": f"Bearer {self.token}", "host": HOST}
        return await self.http.request(method, path, params=query, json=body, headers=headers)


@pytest.fixture
async def http(cloud: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
def driver(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeDriver]:
    """Containers on, with the fake driver, and the queries to a server replaced by a recorder."""
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    settings_google.load.cache_clear()
    fake = FakeDriver()
    # The fake answers the container driver's calls; it is not a Box, so it is cast.
    engine.use(cast(Any, fake))

    async def record(settings: object, row: object, statement: object, database: str = "") -> list:
        return []

    monkeypatch.setattr(engine, "query", record)
    yield fake
    engine.use(None)
    settings_google.load.cache_clear()


async def _client(
    cloud: FastAPI, settings: Settings, http: httpx.AsyncClient, sql_prefix: str | None
) -> Client:
    async with cloud.state.sessions.begin() as session:
        text = await make_google(session, settings, None, sql_prefix=sql_prefix)
    return Client(http, json.loads(text))


@pytest.fixture
async def owner(cloud: FastAPI, cloud_settings: Settings, http: httpx.AsyncClient) -> Client:
    """A key whose SQL prefix is cache-: it sees and changes cache-* instances only."""
    return await _client(cloud, cloud_settings, http, "cache-")


@pytest.fixture
async def other(cloud: FastAPI, cloud_settings: Settings, http: httpx.AsyncClient) -> Client:
    return await _client(cloud, cloud_settings, http, "other-")


def create(client: Client, name: str, *, location: str = LOCATION, body: object = None) -> Any:
    return client.call(
        "POST",
        f"{BASE}/locations/{location}/instances",
        query={"instanceId": name},
        body=CREATE_BODY if body is None else body,
    )


def refusal(response: httpx.Response, status: int, reason: str) -> None:
    """The error object of a Memorystore refusal: its code, and its status name."""
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert error["code"] == status
    assert error["status"] == reason


async def test_a_create_answers_a_kept_operation_that_reads_back(
    owner: Client, driver: FakeDriver
) -> None:
    made = await create(owner, "cache-1")
    assert made.status_code == 200, made.text
    op = made.json()
    assert op["done"] is True
    assert OPERATION.fullmatch(op["name"]) is not None
    assert op["response"]["@type"].endswith(".Instance")
    got = await owner.call(
        "GET", f"{BASE}/locations/{LOCATION}/operations/{op['name'].rsplit('/', 1)[1]}"
    )
    assert got.status_code == 200, got.text
    view = got.json()
    assert view["name"] == op["name"]
    assert view["done"] is True
    assert view["metadata"]["verb"] == "create"
    assert view["metadata"]["target"] == f"projects/p/locations/{LOCATION}/instances/cache-1"
    assert "error" not in view


async def test_an_operation_of_another_prefix_is_not_found(
    owner: Client, other: Client, driver: FakeDriver
) -> None:
    op = (await create(owner, "cache-1")).json()
    name = op["name"].rsplit("/", 1)[1]
    refusal(
        await other.call("GET", f"{BASE}/locations/{LOCATION}/operations/operation-{name[10:]}"),
        404,
        "NOT_FOUND",
    )


async def test_an_unknown_or_foreign_operation_name_is_not_found(
    owner: Client, driver: FakeDriver
) -> None:
    refusal(
        await owner.call("GET", f"{BASE}/locations/{LOCATION}/operations/operation-{'a' * 32}"),
        404,
        "NOT_FOUND",
    )


async def test_the_operations_list_pages_through_both_changes(
    owner: Client, driver: FakeDriver
) -> None:
    await create(owner, "cache-1")
    await create(owner, "cache-2")
    first = await owner.call(
        "GET", f"{BASE}/locations/{LOCATION}/operations", query={"pageSize": "1"}
    )
    assert first.status_code == 200, first.text
    page_one = first.json()
    assert len(page_one["operations"]) == 1
    token = page_one["nextPageToken"]
    second = await owner.call(
        "GET",
        f"{BASE}/locations/{LOCATION}/operations",
        query={"pageSize": "1", "pageToken": token},
    )
    page_two = second.json()
    assert len(page_two["operations"]) == 1
    assert "nextPageToken" not in page_two
    names = {page_one["operations"][0]["name"], page_two["operations"][0]["name"]}
    assert len(names) == 2


async def test_a_list_of_operations_holds_only_the_callers_instances(
    owner: Client, other: Client, driver: FakeDriver
) -> None:
    await create(owner, "cache-1")
    await create(other, "other-1")
    listed = await owner.call("GET", f"{BASE}/locations/{LOCATION}/operations")
    targets = [op["metadata"]["target"] for op in listed.json()["operations"]]
    assert targets == [f"projects/p/locations/{LOCATION}/instances/cache-1"]


async def test_a_bad_operation_token_is_refused(owner: Client, driver: FakeDriver) -> None:
    refusal(
        await owner.call(
            "GET", f"{BASE}/locations/{LOCATION}/operations", query={"pageToken": "not-a-token"}
        ),
        400,
        "INVALID_ARGUMENT",
    )


async def test_a_cancel_of_a_done_operation_is_refused(owner: Client, driver: FakeDriver) -> None:
    op = (await create(owner, "cache-1")).json()
    name = op["name"].rsplit("/", 1)[1]
    refusal(
        await owner.call(
            "POST", f"{BASE}/locations/{LOCATION}/operations/operation-{name[10:]}:cancel"
        ),
        400,
        "FAILED_PRECONDITION",
    )


async def test_a_delete_of_an_operation_removes_its_name(owner: Client, driver: FakeDriver) -> None:
    op = (await create(owner, "cache-1")).json()
    path = f"{BASE}/locations/{LOCATION}/operations/{op['name'].rsplit('/', 1)[1]}"
    deleted = await owner.call("DELETE", path)
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {}
    refusal(await owner.call("GET", path), 404, "NOT_FOUND")


async def test_an_update_is_kept_as_its_own_operation(owner: Client, driver: FakeDriver) -> None:
    await create(owner, "cache-1")
    changed = await owner.call(
        "PATCH",
        f"{BASE}/locations/{LOCATION}/instances/cache-1",
        query={"updateMask": "nodeType"},
        body={"nodeType": "SHARED_CORE_NANO"},
    )
    assert changed.status_code == 200, changed.text
    name = changed.json()["name"].rsplit("/", 1)[1]
    view = (
        await owner.call("GET", f"{BASE}/locations/{LOCATION}/operations/operation-{name[10:]}")
    ).json()
    assert view["metadata"]["verb"] == "update"


async def test_a_delete_under_deletion_protection_is_refused(
    owner: Client, driver: FakeDriver
) -> None:
    await create(owner, "cache-1")
    await owner.call(
        "PATCH",
        f"{BASE}/locations/{LOCATION}/instances/cache-1",
        query={"updateMask": "deletionProtectionEnabled"},
        body={"deletionProtectionEnabled": True},
    )
    refusal(
        await owner.call("DELETE", f"{BASE}/locations/{LOCATION}/instances/cache-1"),
        400,
        "FAILED_PRECONDITION",
    )


async def test_a_delete_keeps_its_operation_readable(owner: Client, driver: FakeDriver) -> None:
    await create(owner, "cache-1")
    deleted = await owner.call("DELETE", f"{BASE}/locations/{LOCATION}/instances/cache-1")
    assert deleted.status_code == 200, deleted.text
    name = deleted.json()["name"].rsplit("/", 1)[1]
    view = (
        await owner.call("GET", f"{BASE}/locations/{LOCATION}/operations/operation-{name[10:]}")
    ).json()
    assert view["metadata"]["verb"] == "delete"


async def test_a_location_that_is_listed_is_read_and_listed(
    owner: Client, driver: FakeDriver
) -> None:
    listed = await owner.call("GET", f"{BASE}/locations")
    assert listed.status_code == 200, listed.text
    assert [loc["locationId"] for loc in listed.json()["locations"]] == [LOCATION]
    got = await owner.call("GET", f"{BASE}/locations/{LOCATION}")
    assert got.status_code == 200, got.text
    assert got.json()["name"] == f"projects/p/locations/{LOCATION}"


async def test_a_location_that_is_not_listed_is_not_found(
    owner: Client, driver: FakeDriver
) -> None:
    refusal(await owner.call("GET", f"{BASE}/locations/mars-1"), 404, "NOT_FOUND")
    refusal(await create(owner, "cache-9", location="mars-1"), 404, "NOT_FOUND")


async def test_a_location_list_takes_no_filter(owner: Client, driver: FakeDriver) -> None:
    refusal(
        await owner.call("GET", f"{BASE}/locations", query={"filter": "x"}),
        400,
        "INVALID_ARGUMENT",
    )


async def test_two_creates_of_one_name_at_once_give_one_success_and_one_conflict(
    owner: Client, driver: FakeDriver
) -> None:
    first, second = await asyncio.gather(create(owner, "cache-1"), create(owner, "cache-1"))
    assert sorted([first.status_code, second.status_code]) == [200, 409]
    loser = first if first.status_code == 409 else second
    assert loser.json()["error"]["status"] == "ALREADY_EXISTS"


async def test_two_creates_past_the_limit_at_once_give_one_success_and_one_refusal(
    owner: Client, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOOGLE_SQL_MAX_INSTANCES", "1")
    settings_google.load.cache_clear()
    first, second = await asyncio.gather(create(owner, "cache-1"), create(owner, "cache-2"))
    assert sorted([first.status_code, second.status_code]) == [200, 429]
    loser = first if first.status_code == 429 else second
    assert loser.json()["error"]["status"] == "RESOURCE_EXHAUSTED"


async def test_containers_off_refuses_a_create_with_a_plain_sentence(
    owner: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "false")
    settings_google.load.cache_clear()
    engine.use(None)
    response = await create(owner, "cache-1")
    assert response.status_code == 400, response.text
    assert "Containers are off" in response.json()["error"]["message"]
    settings_google.load.cache_clear()


async def test_a_name_another_key_owns_is_refused_by_the_prefix(
    other: Client, driver: FakeDriver
) -> None:
    refusal(await create(other, "cache-1"), 403, "PERMISSION_DENIED")
