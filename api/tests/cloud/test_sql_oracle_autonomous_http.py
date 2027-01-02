"""Autonomous Database calls over the server: create checks, lists and pages, changes, and the
lifecycle. The fixtures and the fake container driver are the backups file's."""

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.sql.settings_oracle import sql_settings
from app.cloud.sql.tables_oracle import OracleSqlInstance
from app.config import Settings

from .secrets_support import rsa_pair, store_key
from .sql_support import COMPARTMENT, DATABASE, Api, FakeDriver
from .test_sql_oracle_backups_http import api, driver, http, sql_on  # noqa: F401  (the fixtures)

DB = "/20160918/autonomousDatabases"
OTHER = "ocid1.compartment.oc1..other"


async def _create(api: Api, body: dict | None = None) -> dict:
    response = await api.send("POST", DB, body or DATABASE)
    assert response.status_code == 202, response.text
    return response.json()


def _without(key: str) -> dict:
    return {k: v for k, v in DATABASE.items() if k != key}


async def test_compute_count_is_required(api: Api, driver: FakeDriver) -> None:
    response = await api.send("POST", DB, _without("computeCount"))
    assert response.status_code == 400
    assert "computeCount is required" in response.json()["message"]


async def test_storage_in_tb_is_taken_and_must_agree_with_gb(api: Api, driver: FakeDriver) -> None:
    made = await _create(api, _without("dataStorageSizeInGBs") | {"dataStorageSizeInTBs": 0.5})
    assert made["dataStorageSizeInGBs"] == 512
    disagree = await api.send("POST", DB, DATABASE | {"dataStorageSizeInTBs": 0.5})
    assert disagree.status_code == 400
    assert "disagree" in disagree.json()["message"]
    missing = await api.send("POST", DB, _without("dataStorageSizeInGBs"))
    assert missing.status_code == 400
    assert "required" in missing.json()["message"]
    boolean = await api.send(
        "POST", DB, _without("dataStorageSizeInGBs") | {"dataStorageSizeInTBs": True}
    )
    assert boolean.status_code == 400


async def test_free_tier_and_a_bad_database_name_are_refused(api: Api, driver: FakeDriver) -> None:
    free = await api.send("POST", DB, DATABASE | {"isFreeTier": True})
    assert free.status_code == 501
    assert "Free tier" in free.json()["message"]
    bad = await api.send("POST", DB, DATABASE | {"dbName": "1bad"})
    assert bad.status_code == 400


async def test_the_none_source_the_sdk_sends_makes_a_new_database(
    api: Api, driver: FakeDriver
) -> None:
    # The OCI SDK sends "source": "NONE" on every create, which is a new database, not a copy.
    await _create(api, DATABASE | {"source": "NONE"})


async def test_a_database_made_from_a_source_is_not_built(api: Api, driver: FakeDriver) -> None:
    response = await api.send("POST", DB, DATABASE | {"source": "DATABASE"})
    assert response.status_code == 501
    assert "source" in response.json()["message"]


async def test_a_weak_or_name_holding_password_is_refused(api: Api, driver: FakeDriver) -> None:
    for password in ("Sh0rt", "alllowercase1", "NOLOWERCASE1", "NoDigitsHere", "Admin-Passw0rd"):
        response = await api.send("POST", DB, DATABASE | {"adminPassword": password})
        assert response.status_code == 400, password
    named = await api.send("POST", DB, DATABASE | {"adminPassword": "Appdb-Passw0rd"})
    assert named.status_code == 400
    assert "database name" in named.json()["message"]


async def test_a_name_outside_the_key_prefix_is_refused(
    cloud: FastAPI, http: httpx.AsyncClient, driver: FakeDriver
) -> None:
    private, public = rsa_pair()
    await store_key(cloud, id="pre", cloud="oracle", public_key=public, sql_prefix="zzz-")
    other = Api(http, private, "pre")
    response = await other.send("POST", DB, DATABASE)
    assert response.status_code == 403
    assert response.json()["code"] == "NotAuthorized"


async def test_update_name_must_stay_under_the_key_prefix(
    cloud: FastAPI, http: httpx.AsyncClient, driver: FakeDriver
) -> None:
    private, public = rsa_pair()
    await store_key(cloud, id="pre", cloud="oracle", public_key=public, sql_prefix="a-")
    prefixed = Api(http, private, "pre")
    made = await _create(prefixed, DATABASE | {"displayName": "a-db"})
    moved = await prefixed.send("PUT", f"{DB}/{made['id']}", {"displayName": "b-db"})
    assert moved.status_code == 403
    kept = await prefixed.send("PUT", f"{DB}/{made['id']}", {"displayName": "a-two"})
    assert kept.json()["displayName"] == "a-two"


async def test_the_room_limit_and_the_port_range_refuse_a_create(
    api: Api, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORACLE_SQL_MAX_INSTANCES", "1")
    sql_settings.cache_clear()
    await _create(api)
    full = await api.send("POST", DB, DATABASE | {"dbName": "second"})
    assert full.status_code == 409
    assert full.json()["code"] == "LimitExceeded"


async def test_a_full_port_range_refuses_a_create(
    api: Api, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORACLE_SQL_PORT_FROM", "26300")
    monkeypatch.setenv("ORACLE_SQL_PORT_TO", "26300")
    sql_settings.cache_clear()
    await _create(api)
    held = await api.send("POST", DB, DATABASE | {"dbName": "second"})
    assert held.status_code == 409
    assert "No port" in held.json()["message"]


async def test_a_failing_container_is_an_internal_error(api: Api, driver: FakeDriver) -> None:
    driver.failure = "The container engine is down."
    response = await api.send("POST", DB, DATABASE)
    assert response.status_code == 500
    assert response.json()["code"] == "InternalServerError"
    assert response.json()["message"] == "The container engine is down."


async def test_lists_filter_and_page(api: Api, driver: FakeDriver) -> None:
    first = await _create(api)
    second = await _create(api, DATABASE | {"dbName": "other", "displayName": "second"})
    by_workload = await api.send("GET", DB, query=f"compartmentId={COMPARTMENT}&dbWorkload=OLTP")
    assert len(by_workload.json()) == 2
    by_name = await api.send("GET", DB, query=f"compartmentId={COMPARTMENT}&displayName=second")
    assert [item["id"] for item in by_name.json()] == [second["id"]]
    stopped = await api.send("GET", DB, query=f"compartmentId={COMPARTMENT}&lifecycleState=STOPPED")
    assert stopped.json() == []
    bad = await api.send("GET", DB, query=f"compartmentId={COMPARTMENT}&lifecycleState=BOGUS")
    assert bad.status_code == 400

    page = await api.send("GET", DB, query=f"compartmentId={COMPARTMENT}&limit=1")
    assert [item["id"] for item in page.json()] == [first["id"]]
    token = page.headers["opc-next-page"]
    following = await api.send("GET", DB, query=f"compartmentId={COMPARTMENT}&limit=1&page={token}")
    assert [item["id"] for item in following.json()] == [second["id"]]
    other_list = await api.send(
        "GET", DB, query=f"compartmentId={COMPARTMENT}&dbWorkload=DW&limit=1&page={token}"
    )
    assert other_list.status_code == 400
    garbled = await api.send("GET", DB, query=f"compartmentId={COMPARTMENT}&page=garbled")
    assert garbled.status_code == 400


async def test_a_page_token_with_a_text_position_is_refused(
    api: Api, driver: FakeDriver, cloud_settings: Settings
) -> None:
    from app.cloud import auth, secret_store
    from app.cloud.sql import oracle_rows, oracle_shape

    await _create(api)
    query = {"compartmentId": COMPARTMENT, "limit": "1"}
    token = secret_store.seal_page(
        auth.server_secret(cloud_settings),
        oracle_rows.PAGE_CLOUD,
        oracle_shape.page_digest(query),
        {"after": "first"},
    )
    response = await api.send("GET", DB, query=f"compartmentId={COMPARTMENT}&limit=1&page={token}")
    assert response.status_code == 400


async def test_a_storage_change_is_not_built_and_the_same_size_is_kept(
    api: Api, driver: FakeDriver
) -> None:
    made = await _create(api)
    resized = await api.send("PUT", f"{DB}/{made['id']}", {"dataStorageSizeInGBs": 20})
    assert resized.status_code == 501
    same = await api.send("PUT", f"{DB}/{made['id']}", {"dataStorageSizeInGBs": 10})
    assert same.status_code == 200


async def test_update_changes_the_settings_and_the_admin_password(
    api: Api, driver: FakeDriver
) -> None:
    made = await _create(api)
    changed = await api.send(
        "PUT",
        f"{DB}/{made['id']}",
        {
            "dbWorkload": "DW",
            "computeModel": "OCPU",
            "licenseModel": "BRING_YOUR_OWN_LICENSE",
            "freeformTags": {"team": "ops"},
            "definedTags": {"ns": {"k": "v"}},
            "adminPassword": "NewPassw0rd1",
        },
    )
    assert changed.status_code == 200, changed.text
    body = changed.json()
    assert body["dbWorkload"] == "DW"
    assert body["computeModel"] == "OCPU"
    assert body["licenseModel"] == "BRING_YOUR_OWN_LICENSE"
    assert body["freeformTags"] == {"team": "ops"}
    assert body["definedTags"] == {"ns": {"k": "v"}}
    assert any(env.get("PW") == "NewPassw0rd1" for _, env in driver.execs)


async def test_a_password_change_needs_an_available_database(api: Api, driver: FakeDriver) -> None:
    made = await _create(api)
    await api.send("POST", f"{DB}/{made['id']}/actions/stop")
    response = await api.send("PUT", f"{DB}/{made['id']}", {"adminPassword": "NewPassw0rd1"})
    assert response.status_code == 409
    assert response.json()["code"] == "IncorrectState"


async def test_a_resize_needs_an_available_or_unavailable_database(
    api: Api, driver: FakeDriver
) -> None:
    made = await _create(api)
    await api.send("POST", f"{DB}/{made['id']}/actions/stop")
    response = await api.send("PUT", f"{DB}/{made['id']}", {"computeCount": 2})
    assert response.status_code == 409


async def test_a_failed_resize_stays_unavailable_until_the_next_change_works(
    api: Api, driver: FakeDriver
) -> None:
    made = await _create(api)
    driver.refuse = "The memory would pass the total limit."
    failed = await api.send("PUT", f"{DB}/{made['id']}", {"computeCount": 2})
    assert failed.status_code == 200
    assert failed.json()["lifecycleState"] == "UNAVAILABLE"
    driver.refuse = None
    again = await api.send("PUT", f"{DB}/{made['id']}", {"computeCount": 2})
    assert again.json()["lifecycleState"] == "AVAILABLE"
    assert again.json()["computeCount"] == 2


async def test_restart_and_start_follow_the_state(api: Api, driver: FakeDriver) -> None:
    made = await _create(api)
    running = await api.send("POST", f"{DB}/{made['id']}/actions/start")
    assert running.status_code == 409
    restarted = await api.send("POST", f"{DB}/{made['id']}/actions/restart")
    assert restarted.json()["lifecycleState"] == "AVAILABLE"
    assert any(call[0] == "stop" for call in driver.calls)
    assert any(call[0] == "start" for call in driver.calls)
    await api.send("POST", f"{DB}/{made['id']}/actions/stop")
    stopped_restart = await api.send("POST", f"{DB}/{made['id']}/actions/restart")
    assert stopped_restart.status_code == 409


async def test_change_compartment_moves_the_database(api: Api, driver: FakeDriver) -> None:
    made = await _create(api)
    moved = await api.send(
        "POST", f"{DB}/{made['id']}/actions/changeCompartment", {"compartmentId": OTHER}
    )
    assert moved.status_code == 202
    got = await api.send("GET", f"{DB}/{made['id']}")
    assert got.json()["compartmentId"] == OTHER


async def test_a_second_delete_is_refused(api: Api, driver: FakeDriver) -> None:
    made = await _create(api)
    assert (await api.send("DELETE", f"{DB}/{made['id']}")).status_code == 202
    again = await api.send("DELETE", f"{DB}/{made['id']}")
    assert again.status_code == 409


async def test_a_start_without_a_container_changes_only_the_state(
    cloud: FastAPI, api: Api, driver: FakeDriver
) -> None:
    made = await _create(api)
    await api.send("POST", f"{DB}/{made['id']}/actions/stop")
    async with cloud.state.sessions.begin() as session:
        row = await session.get(OracleSqlInstance, int(made["id"].rsplit(".", 1)[-1], 16))
        assert row is not None
        row.container = None
    started = await api.send("POST", f"{DB}/{made['id']}/actions/start")
    assert started.json()["lifecycleState"] == "AVAILABLE"
    assert not any(call[0] == "start" for call in driver.calls)
