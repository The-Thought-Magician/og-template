"""Autonomous Database and OCI Cache calls, over the server, with a fake container driver."""

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.sql import oracle_engine as engine
from app.cloud.sql.settings_oracle import sql_settings

from .secrets_support import rsa_pair, store_key
from .sql_support import CLUSTER, COMPARTMENT, DATABASE, HASH, KEY, USER, Api, FakeDriver

DB = "/20160918/autonomousDatabases"
CACHE = "/20220315"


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


async def test_off_by_default_is_refused(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORACLE_SQL_ENABLED", "false")
    sql_settings.cache_clear()
    response = await api.send("GET", DB, query=f"compartmentId={COMPARTMENT}")
    assert response.status_code == 503
    assert response.json()["code"] == "ServiceUnavailable"


async def test_database_create_get_list_and_work_request(api: Api, driver: FakeDriver) -> None:
    response = await api.send("POST", DB, DATABASE)
    assert response.status_code == 202
    body = response.json()
    assert body["lifecycleState"] == "AVAILABLE"
    assert body["dbWorkload"] == "OLTP"
    assert response.headers["opc-work-request-id"].startswith("ocid1.workrequest.oc1..")
    assert any(call[0] == "run" for call in driver.calls)

    got = await api.send("GET", f"{DB}/{body['id']}")
    assert got.json()["displayName"] == "app-db"
    listed = await api.send("GET", DB, query=f"compartmentId={COMPARTMENT}")
    assert [item["id"] for item in listed.json()] == [body["id"]]
    work = await api.send("GET", "/20160918/workRequests", query=f"compartmentId={COMPARTMENT}")
    assert len(work.json()) == 1


async def test_database_stop_start_delete(api: Api, driver: FakeDriver) -> None:
    ocid = (await api.send("POST", DB, DATABASE)).json()["id"]
    stopped = await api.send("POST", f"{DB}/{ocid}/actions/stop")
    assert stopped.json()["lifecycleState"] == "STOPPED"
    again = await api.send("POST", f"{DB}/{ocid}/actions/stop")
    assert again.status_code == 409
    started = await api.send("POST", f"{DB}/{ocid}/actions/start")
    assert started.json()["lifecycleState"] == "AVAILABLE"
    deleted = await api.send("DELETE", f"{DB}/{ocid}")
    assert deleted.status_code == 202
    gone = await api.send("GET", f"{DB}/{ocid}")
    assert gone.json()["lifecycleState"] == "TERMINATED"
    assert any(call[0] == "volume_remove" for call in driver.calls)


async def test_oracle_only_fields_are_refused(api: Api, driver: FakeDriver) -> None:
    response = await api.send("POST", DB, DATABASE | {"dbVersion": "19c"})
    assert response.status_code == 501
    assert response.json()["code"] == "MethodNotImplemented"
    assert "Oracle" in response.json()["message"]


async def test_wallet_is_refused_by_route(api: Api) -> None:
    ocid = "ocid1.autonomousdatabase.oc1..1"
    response = await api.send("GET", f"{DB}/{ocid}/wallet")
    assert response.status_code == 501


async def test_containers_off_refuses_create(
    api: Api, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine, "containers_on", lambda: False)
    response = await api.send("POST", DB, DATABASE)
    assert response.status_code == 503
    assert driver.calls == []


async def test_driver_refusal_removes_the_volume(api: Api, driver: FakeDriver) -> None:
    driver.refuse = "The memory would pass the total limit."
    response = await api.send("POST", DB, DATABASE)
    assert response.status_code == 409
    assert response.json()["code"] == "LimitExceeded"
    assert any(call[0] == "volume_remove" for call in driver.calls)


async def test_other_key_sees_no_instance_of_another_prefix(
    cloud: FastAPI, api: Api, http: httpx.AsyncClient, driver: FakeDriver
) -> None:
    ocid = (await api.send("POST", DB, DATABASE)).json()["id"]
    private, public = rsa_pair()
    limited = "ocid1.tenancy.oc1..limited"
    await store_key(cloud, id=limited, cloud="oracle", public_key=public, sql_prefix="other-")
    other = Api(http, private, limited)
    response = await other.send("GET", f"{DB}/{ocid}")
    assert response.status_code == 404
    assert response.json()["code"] == "NotAuthorizedOrNotFound"


async def test_cluster_attach_and_detach_user(api: Api, driver: FakeDriver) -> None:
    cluster = (await api.send("POST", f"{CACHE}/redisClusters", CLUSTER)).json()
    assert cluster["lifecycleState"] == "ACTIVE"
    assert cluster["softwareVersion"] == "VALKEY_8_1"
    user = (await api.send("POST", f"{CACHE}/ociCacheUsers", USER)).json()
    attach = await api.send(
        "POST",
        f"{CACHE}/redisClusters/{cluster['id']}/actions/attachOciCacheUsers",
        {"ociCacheUsers": [user["id"]]},
    )
    assert attach.status_code == 202
    attached = await api.send(
        "POST", f"{CACHE}/redisClusters/{cluster['id']}/actions/getOciCacheUsers"
    )
    assert attached.json()["items"] == [{"ociCacheUserId": user["id"]}]
    assert any(call[0] == "execute" and "SETUSER" in call for call in driver.calls)
    assert f"#{HASH}" in [item for call in driver.calls for item in call]
    detach = await api.send(
        "POST",
        f"{CACHE}/redisClusters/{cluster['id']}/actions/detachOciCacheUsers",
        {"ociCacheUsers": [user["id"]]},
    )
    assert detach.status_code == 202
    after = await api.send(
        "POST", f"{CACHE}/redisClusters/{cluster['id']}/actions/getOciCacheUsers"
    )
    assert after.json()["items"] == []


async def test_redis_version_is_refused(api: Api, driver: FakeDriver) -> None:
    response = await api.send(
        "POST", f"{CACHE}/redisClusters", CLUSTER | {"softwareVersion": "REDIS_7_0"}
    )
    assert response.status_code == 501
    assert response.json()["code"] == "MethodNotImplemented"


async def test_defaults_and_engine_options(api: Api) -> None:
    defaults = await api.send("GET", f"{CACHE}/ociCacheDefaultConfigSets")
    assert len(defaults.json()["items"]) == 3
    options = await api.send("GET", f"{CACHE}/ociCacheEngineOptions")
    assert "VALKEY_9_2" in options.json()["items"][0]["engineVersions"]


async def test_config_set_rejects_an_unknown_parameter(api: Api) -> None:
    body = {
        "compartmentId": COMPARTMENT,
        "displayName": "tuned",
        "softwareVersion": "VALKEY_8_1",
        "configurationDetails": {"items": [{"configKey": "save", "configValue": "1"}]},
    }
    response = await api.send("POST", f"{CACHE}/ociCacheConfigSets", body)
    assert response.status_code == 400
    assert response.json()["code"] == "InvalidParameter"
