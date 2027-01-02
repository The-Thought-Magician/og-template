"""Autonomous Database backups and restores over the server, with a fake container driver.

Nothing here starts a container: the fake driver records each call, and the dump output is set by
the test. The file sizes come from that output, so the size limit is tested with a big number.
"""

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.call import Refused
from app.cloud.containers.driver import ExecResult, Started
from app.cloud.containers.spec import ContainerSpec
from app.cloud.sql import oracle_engine as engine
from app.cloud.sql.settings_oracle import sql_settings
from app.cloud.sql.tables_oracle import OracleSqlBackup, OracleSqlInstance

from .secrets_support import rsa_pair, store_key
from .sql_support import COMPARTMENT, DATABASE, KEY, Api, FakeDriver

DB = "/20160918/autonomousDatabases"
BK = "/20160918/autonomousDatabaseBackups"
HUGE = str(10**13)


@pytest.fixture(autouse=True)
def sql_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("ORACLE_SQL_ENABLED", "true")
    sql_settings.cache_clear()
    yield
    sql_settings.cache_clear()


@pytest.fixture(autouse=True)
def driver(monkeypatch: pytest.MonkeyPatch) -> FakeDriver:
    """Containers are on, and every container call goes to this fake: no Docker is touched."""
    fake = FakeDriver(output="2048")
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


async def _database(api: Api) -> str:
    response = await api.send("POST", DB, DATABASE)
    assert response.status_code == 202
    return str(response.json()["id"])


async def _backup(api: Api, database: str, **extra: object) -> dict:
    response = await api.send(
        "POST", BK, {"autonomousDatabaseId": database, "displayName": "first"} | extra
    )
    assert response.status_code == 202, response.text
    return response.json()


async def test_backup_create_get_and_list(api: Api, driver: FakeDriver) -> None:
    database = await _database(api)
    made = await _backup(api, database)
    assert made["lifecycleState"] == "ACTIVE"
    assert made["type"] == "FULL"
    assert made["isRestorable"] is True
    assert made["retentionPeriodInDays"] is None
    assert made["id"].startswith("ocid1.autonomousdatabasebackup.oc1..")
    assert any(call[0] == "execute" and "pg_dump" in call for call in driver.calls)
    got = await api.send("GET", f"{BK}/{made['id']}")
    assert got.json()["displayName"] == "first"
    listed = await api.send("GET", BK, query=f"autonomousDatabaseId={database}")
    assert [item["id"] for item in listed.json()] == [made["id"]]


async def test_long_term_backup_needs_retention(api: Api) -> None:
    database = await _database(api)
    missing = await api.send(
        "POST", BK, {"autonomousDatabaseId": database, "isLongTermBackup": True}
    )
    assert missing.status_code == 400
    assert missing.json()["code"] == "InvalidParameter"
    kept = await _backup(api, database, isLongTermBackup=True, retentionPeriodInDays=30)
    assert kept["type"] == "LONGTERM"
    assert kept["retentionPeriodInDays"] == 30
    assert kept["timeAvailableTill"] is not None


async def test_retention_without_long_term_is_refused(api: Api) -> None:
    database = await _database(api)
    response = await api.send(
        "POST", BK, {"autonomousDatabaseId": database, "retentionPeriodInDays": 7}
    )
    assert response.status_code == 400
    assert "isLongTermBackup" in response.json()["message"]


async def test_object_storage_destination_is_refused(api: Api) -> None:
    database = await _database(api)
    response = await api.send(
        "POST", BK, {"autonomousDatabaseId": database, "backupDestinationDetails": {"type": "NFS"}}
    )
    assert response.status_code == 501
    assert response.json()["code"] == "MethodNotImplemented"


async def test_backup_needs_an_available_database(api: Api) -> None:
    database = await _database(api)
    await api.send("POST", f"{DB}/{database}/actions/stop")
    response = await api.send("POST", BK, {"autonomousDatabaseId": database})
    assert response.status_code == 409
    assert response.json()["code"] == "IncorrectState"


async def test_failed_dump_is_refused_and_its_file_removed(api: Api, driver: FakeDriver) -> None:
    database = await _database(api)
    driver.exit_code = 1
    response = await api.send("POST", BK, {"autonomousDatabaseId": database})
    assert response.status_code == 409
    assert any(call[0] == "execute" and "rm" in call for call in driver.calls)


async def test_dump_over_the_limit_is_refused(api: Api, driver: FakeDriver) -> None:
    database = await _database(api)
    driver.output = HUGE
    response = await api.send("POST", BK, {"autonomousDatabaseId": database})
    assert response.status_code == 409
    assert response.json()["code"] == "LimitExceeded"


async def test_update_retention_only_for_long_term(api: Api) -> None:
    database = await _database(api)
    full = await _backup(api, database)
    refused = await api.send("PUT", f"{BK}/{full['id']}", {"retentionPeriodInDays": 10})
    assert refused.status_code == 400
    kept = await _backup(api, database, isLongTermBackup=True, retentionPeriodInDays=5)
    changed = await api.send("PUT", f"{BK}/{kept['id']}", {"retentionPeriodInDays": 10})
    assert changed.status_code == 200
    assert changed.json()["retentionPeriodInDays"] == 10
    other = await api.send("PUT", f"{BK}/{kept['id']}", {"displayName": "renamed"})
    assert other.status_code == 400


async def test_delete_backup_removes_its_file_in_a_short_container(
    api: Api, driver: FakeDriver
) -> None:
    database = await _database(api)
    made = await _backup(api, database)
    deleted = await api.send("DELETE", f"{BK}/{made['id']}")
    assert deleted.status_code == 202
    after = await api.send("GET", f"{BK}/{made['id']}")
    assert after.json()["lifecycleState"] == "DELETED"
    assert any(call[0] == "stop" for call in driver.calls)
    assert any(call[0] == "remove" for call in driver.calls)
    again = await api.send("DELETE", f"{BK}/{made['id']}")
    assert again.status_code == 409


async def test_restore_latest_and_by_time(api: Api, driver: FakeDriver) -> None:
    database = await _database(api)
    await _backup(api, database)
    latest = await api.send("POST", f"{DB}/{database}/actions/restore", {"latest": True})
    assert latest.status_code == 202
    assert any(call[0] == "execute" and "pg_restore" in call for call in driver.calls)
    early = await api.send(
        "POST", f"{DB}/{database}/actions/restore", {"timestamp": "2000-01-01T00:00:00+00:00"}
    )
    assert early.status_code == 400
    later = await api.send(
        "POST", f"{DB}/{database}/actions/restore", {"timestamp": "2999-01-01T00:00:00+00:00"}
    )
    assert later.status_code == 202


async def test_restore_needs_exactly_one_choice(api: Api) -> None:
    database = await _database(api)
    neither = await api.send("POST", f"{DB}/{database}/actions/restore", {})
    assert neither.status_code == 400
    both = await api.send(
        "POST",
        f"{DB}/{database}/actions/restore",
        {"latest": True, "timestamp": "2999-01-01T00:00:00+00:00"},
    )
    assert both.status_code == 400


async def test_restore_scn_and_naive_time_are_refused(api: Api) -> None:
    database = await _database(api)
    scn = await api.send("POST", f"{DB}/{database}/actions/restore", {"databaseSCN": "123"})
    assert scn.status_code == 501
    naive = await api.send(
        "POST", f"{DB}/{database}/actions/restore", {"timestamp": "2999-01-01T00:00:00"}
    )
    assert naive.status_code == 400
    assert "time zone" in naive.json()["message"]


async def test_failed_restore_is_an_error(api: Api, driver: FakeDriver) -> None:
    database = await _database(api)
    await _backup(api, database)
    driver.exit_code = 1
    response = await api.send("POST", f"{DB}/{database}/actions/restore", {"latest": True})
    assert response.status_code == 500
    assert response.json()["code"] == "InternalServerError"


async def test_termination_marks_backups_deleted(api: Api) -> None:
    database = await _database(api)
    made = await _backup(api, database)
    await api.send("DELETE", f"{DB}/{database}")
    after = await api.send("GET", f"{BK}/{made['id']}")
    assert after.json()["lifecycleState"] == "DELETED"


async def test_resize_runs_the_new_size(
    api: Api, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = await _database(api)
    specs: list[ContainerSpec] = []
    original = driver.run

    async def capture(spec: ContainerSpec) -> Started:
        specs.append(spec)
        return await original(spec)

    monkeypatch.setattr(driver, "run", capture)
    response = await api.send("PUT", f"{DB}/{database}", {"computeCount": 2})
    assert response.status_code == 200
    assert specs[-1].cpus == 2.0
    assert specs[-1].memory_mb == 2 * sql_settings().oracle_sql_memory_per_cpu_mb


async def test_other_prefix_sees_no_backup(
    cloud: FastAPI, api: Api, http: httpx.AsyncClient, driver: FakeDriver
) -> None:
    database = await _database(api)
    made = await _backup(api, database)
    private, public = rsa_pair()
    await store_key(cloud, id="other", cloud="oracle", public_key=public, sql_prefix="zzz-")
    other = Api(http, private, "other")
    assert (await other.send("GET", f"{BK}/{made['id']}")).status_code == 404
    listed = await other.send("GET", BK, query=f"compartmentId={COMPARTMENT}")
    assert listed.json() == []


async def test_run_in_without_a_container_is_refused() -> None:
    row = OracleSqlInstance(kind="autonomous", scope="", name="x", state="AVAILABLE", settings={})
    with pytest.raises(Refused) as caught:
        await engine.run_in(row, ["true"])
    assert caught.value.status == 409


async def _changed(cloud: FastAPI, row_id: int, model: type, **values: object) -> None:
    """Sets columns of one row directly, for a state the API cannot reach (a test of a guard)."""
    async with cloud.state.sessions.begin() as session:
        row = await session.get(model, row_id)
        assert row is not None
        for name, value in values.items():
            setattr(row, name, value)


def _row_id(value: str) -> int:
    return int(value.rsplit(".", 1)[-1], 16)


async def test_backup_list_filters_by_name_state_and_type(api: Api, driver: FakeDriver) -> None:
    database = await _database(api)
    await _backup(api, database, displayName="first")
    long_term = await _backup(
        api, database, displayName="second", isLongTermBackup=True, retentionPeriodInDays=5
    )
    by_name = await api.send("GET", BK, query="displayName=second")
    assert [item["id"] for item in by_name.json()] == [long_term["id"]]
    active = await api.send("GET", BK, query="lifecycleState=ACTIVE")
    assert len(active.json()) == 2
    kind = await api.send("GET", BK, query="type=LONGTERM")
    assert [item["id"] for item in kind.json()] == [long_term["id"]]
    bad = await api.send("GET", BK, query="type=BOGUS")
    assert bad.status_code == 400


async def test_a_backup_name_must_stay_under_the_key_prefix(
    cloud: FastAPI, http: httpx.AsyncClient, driver: FakeDriver
) -> None:
    private, public = rsa_pair()
    await store_key(cloud, id="pre", cloud="oracle", public_key=public, sql_prefix="a-")
    prefixed = Api(http, private, "pre")
    database = (await prefixed.send("POST", DB, DATABASE | {"displayName": "a-db"})).json()
    refused = await prefixed.send(
        "POST", BK, {"autonomousDatabaseId": database["id"], "displayName": "zz"}
    )
    assert refused.status_code == 403


async def test_a_backup_needs_a_running_container(
    cloud: FastAPI, api: Api, driver: FakeDriver
) -> None:
    database = await _database(api)
    await _changed(cloud, _row_id(database), OracleSqlInstance, container=None)
    response = await api.send("POST", BK, {"autonomousDatabaseId": database})
    assert response.status_code == 409
    assert "container" in response.json()["message"]


async def test_a_failed_dump_is_refused_even_when_its_cleanup_is_refused_too(
    api: Api, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = await _database(api)

    async def run_in(
        row: object, command: list[str], *args: object, **kwargs: object
    ) -> ExecResult:
        if command[0] == "rm":
            raise Refused("IncorrectState", "The instance has no running container.", 409)
        return ExecResult(exit_code=1, output="")

    monkeypatch.setattr(engine, "run_in", run_in)
    response = await api.send("POST", BK, {"autonomousDatabaseId": database})
    assert response.status_code == 409
    assert "could not be dumped" in response.json()["message"]


async def test_restore_time_must_be_a_time_with_a_zone(api: Api, driver: FakeDriver) -> None:
    database = await _database(api)
    await _backup(api, database)
    restore = f"/20160918/autonomousDatabases/{database}/actions/restore"
    garbled = await api.send("POST", restore, {"timestamp": "yesterday"})
    assert garbled.status_code == 400
    assert "not a time" in garbled.json()["message"]
    naive = await api.send("POST", restore, {"timestamp": "2020-01-01T00:00:00"})
    assert naive.status_code == 400
    assert "time zone" in naive.json()["message"]


async def test_restore_needs_an_available_database_and_a_usable_backup(
    cloud: FastAPI, api: Api, driver: FakeDriver
) -> None:
    database = await _database(api)
    restore = f"/20160918/autonomousDatabases/{database}/actions/restore"
    no_backup = await api.send("POST", restore, {"latest": True})
    assert no_backup.status_code == 400
    await _backup(api, database)
    before_any = await api.send("POST", restore, {"timestamp": "2000-01-01T00:00:00+00:00"})
    assert before_any.status_code == 400
    await api.send("POST", f"{DB}/{database}/actions/stop")
    stopped = await api.send("POST", restore, {"latest": True})
    assert stopped.status_code == 409


async def test_an_expired_long_term_backup_is_not_restored(
    cloud: FastAPI, api: Api, driver: FakeDriver
) -> None:
    database = await _database(api)
    kept = await _backup(api, database, isLongTermBackup=True, retentionPeriodInDays=1)
    await _changed(
        cloud,
        _row_id(kept["id"]),
        OracleSqlBackup,
        time_ended=datetime.now(UTC) - timedelta(days=3),
    )
    restore = f"/20160918/autonomousDatabases/{database}/actions/restore"
    response = await api.send("POST", restore, {"latest": True})
    assert response.status_code == 400


async def test_a_backup_is_not_changed_once_deleted(api: Api, driver: FakeDriver) -> None:
    database = await _database(api)
    made = await _backup(api, database, isLongTermBackup=True, retentionPeriodInDays=5)
    await api.send("DELETE", f"{BK}/{made['id']}")
    response = await api.send("PUT", f"{BK}/{made['id']}", {"retentionPeriodInDays": 9})
    assert response.status_code == 409


async def test_a_backup_of_a_database_with_no_volume_is_gone(
    cloud: FastAPI, api: Api, driver: FakeDriver
) -> None:
    database = await _database(api)
    made = await _backup(api, database)
    await _changed(cloud, _row_id(database), OracleSqlInstance, volume=None)
    response = await api.send("DELETE", f"{BK}/{made['id']}")
    assert response.status_code == 409
    assert "gone" in response.json()["message"]
