"""Autonomous Database and OCI Cache over the server, with a fake container driver.

An admin password reaches the container only in its environment. A database or cache whose new
container does not start is kept in its failed state with its volume, and the same change tries it
again. Every refusal here has a test. Written, not run.
"""

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.sql import box
from app.cloud.sql import oracle_engine as engine
from app.cloud.sql.settings_oracle import sql_settings

from .secrets_support import rsa_pair, store_key
from .sql_support import CLUSTER, DATABASE, KEY, Api, FakeDriver

DB = "/20160918/autonomousDatabases"
CACHE = "/20220315"
NEW_PASSWORD = "Fresh-Passw0rd-Long"


@pytest.fixture(autouse=True)
def sql_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("ORACLE_SQL_ENABLED", "true")
    sql_settings.cache_clear()
    yield
    sql_settings.cache_clear()


@pytest.fixture
def driver(monkeypatch: pytest.MonkeyPatch) -> FakeDriver:
    fake = FakeDriver()
    monkeypatch.setattr(engine, "containers_on", lambda: True)
    monkeypatch.setattr(engine, "driver", lambda: fake)
    return fake


@pytest.fixture
async def http(cloud: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def api(cloud: FastAPI, http: httpx.AsyncClient) -> Api:
    private, public = rsa_pair()
    await store_key(cloud, id=KEY, cloud="oracle", public_key=public, sql_prefix="")
    return Api(http, private, KEY)


async def test_a_new_admin_password_reaches_the_script_in_its_environment_only(
    api: Api, driver: FakeDriver
) -> None:
    ocid = (await api.send("POST", DB, DATABASE)).json()["id"]
    before = len(driver.execs)
    changed = await api.send("PUT", f"{DB}/{ocid}", {"adminPassword": NEW_PASSWORD})
    assert changed.status_code < 300
    new = driver.execs[before:]
    assert new == [
        (
            ["sh", "-c", box.SET_PASSWORD_SCRIPT],
            {"PW": NEW_PASSWORD, "ROLE": "admin", "DB": "appdb"},
        )
    ]
    assert not any(NEW_PASSWORD in word for words, _ in driver.execs for word in words)


async def test_a_weak_admin_password_is_refused_and_no_command_runs(
    api: Api, driver: FakeDriver
) -> None:
    ocid = (await api.send("POST", DB, DATABASE)).json()["id"]
    before = len(driver.execs)
    refused = await api.send("PUT", f"{DB}/{ocid}", {"adminPassword": "weak"})
    assert refused.status_code == 400
    assert len(driver.execs) == before


async def test_a_cache_that_does_not_restart_is_failed_with_its_volume_and_can_be_deleted(
    api: Api, driver: FakeDriver
) -> None:
    cluster = (await api.send("POST", f"{CACHE}/redisClusters", CLUSTER)).json()
    driver.refuse = "The memory would pass the total limit."
    changed = await api.send(
        "PUT", f"{CACHE}/redisClusters/{cluster['id']}", {"nodeMemoryInGBs": 2}
    )
    assert changed.status_code < 300
    got = await api.send("GET", f"{CACHE}/redisClusters/{cluster['id']}")
    assert got.json()["lifecycleState"] == "FAILED"
    assert not any(call[0] == "volume_remove" for call in driver.calls)
    deleted = await api.send("DELETE", f"{CACHE}/redisClusters/{cluster['id']}")
    assert deleted.status_code < 300
    assert any(call[0] == "volume_remove" for call in driver.calls)


async def test_a_failed_cache_is_tried_again_by_the_same_change(
    api: Api, driver: FakeDriver
) -> None:
    cluster = (await api.send("POST", f"{CACHE}/redisClusters", CLUSTER)).json()
    driver.refuse = "The memory would pass the total limit."
    await api.send("PUT", f"{CACHE}/redisClusters/{cluster['id']}", {"nodeMemoryInGBs": 2})
    driver.refuse = None
    again = await api.send("PUT", f"{CACHE}/redisClusters/{cluster['id']}", {"nodeMemoryInGBs": 2})
    assert again.status_code < 300
    got = await api.send("GET", f"{CACHE}/redisClusters/{cluster['id']}")
    assert got.json()["lifecycleState"] == "ACTIVE"


async def test_a_database_that_does_not_restart_is_unavailable_and_is_tried_again(
    api: Api, driver: FakeDriver
) -> None:
    ocid = (await api.send("POST", DB, DATABASE)).json()["id"]
    driver.refuse = "The memory would pass the total limit."
    await api.send("PUT", f"{DB}/{ocid}", {"cpuCoreCount": 2})
    got = await api.send("GET", f"{DB}/{ocid}")
    assert got.json()["lifecycleState"] == "UNAVAILABLE"
    assert not any(call[0] == "volume_remove" for call in driver.calls)
    driver.refuse = None
    await api.send("PUT", f"{DB}/{ocid}", {"cpuCoreCount": 2})
    got = await api.send("GET", f"{DB}/{ocid}")
    assert got.json()["lifecycleState"] == "AVAILABLE"


async def test_a_stopped_database_refuses_a_new_size_with_no_container_change(
    api: Api, driver: FakeDriver
) -> None:
    ocid = (await api.send("POST", DB, DATABASE)).json()["id"]
    await api.send("POST", f"{DB}/{ocid}/actions/stop")
    before = len(driver.calls)
    refused = await api.send("PUT", f"{DB}/{ocid}", {"cpuCoreCount": 2})
    assert refused.status_code == 409
    assert len(driver.calls) == before
