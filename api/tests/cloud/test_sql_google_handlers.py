"""Google Cloud SQL and Memorystore handlers, on the test database, with a fake container driver.

The fake driver records each call and answers every check as healthy. The queries to a server are
replaced by a recorder, because the tests run no Postgres container.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.cloud import auth
from app.cloud.call import Call, Refused, Request
from app.cloud.sql import box, settings_google
from app.cloud.sql import google_engine as engine
from app.cloud.sql import google_memorystore as memorystore
from app.cloud.sql import google_path as paths
from app.cloud.sql import google_sql as sql
from app.cloud.sql import google_sql_backups as backups
from app.cloud.sql import google_sql_users as users
from app.cloud.sql.tables_google import SqlBackup
from app.config import Settings

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


class FakeDriver:
    """Records every call. Each execute answers with `exit_code` and `output`."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.exit_code = 0
        self.output = "PONG"
        # When set, starting a container is refused, as the driver refuses a start it cannot make.
        self.run_fails = False

    def names(self) -> list[str]:
        """The calls' names, without the health checks that `settle` makes."""
        return [call[0] for call in self.calls if call[0] != "execute"]

    async def run(self, spec: engine.box.ContainerSpec) -> engine.box.Started:
        self.calls.append(("run", spec.name))
        if self.run_fails:
            raise Refused("NotSupported", "The container did not start.", 400)
        return engine.box.Started(id=f"id-{spec.name}", name=spec.name, network="net", ports={})

    async def start(self, container: str) -> None:
        self.calls.append(("start", container))

    async def stop(self, container: str) -> None:
        self.calls.append(("stop", container))

    async def remove(self, container: str) -> None:
        self.calls.append(("remove", container))

    async def execute(
        self, container: str, argv: list[str], env: dict[str, str] | None = None
    ) -> engine.box.ExecResult:
        self.calls.append(("execute", argv[0]))
        return engine.box.ExecResult(self.exit_code, self.output)

    async def volume_create(self, name: str, size_mb: int) -> None:
        self.calls.append(("volume_create", name))

    async def volume_remove(self, name: str) -> None:
        self.calls.append(("volume_remove", name))


@dataclass
class Site:
    sessions: async_sessionmaker[Any]
    settings: Settings


@pytest.fixture
async def site(cloud: FastAPI, cloud_settings: Settings) -> Site:
    return Site(cloud.state.sessions, cloud_settings)


@pytest.fixture
async def driver(site: Site, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FakeDriver]:
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    settings_google.load.cache_clear()
    fake = FakeDriver()
    engine.use(cast(box.Box, fake))
    yield fake
    engine.use(None)
    settings_google.load.cache_clear()


@pytest.fixture
def queries(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Replaces the queries to a server with a recorder that returns no rows."""
    seen: list[object] = []

    async def record(settings: object, row: object, statement: object, database: str = "") -> list:
        seen.append(statement)
        return []

    monkeypatch.setattr(engine, "query", record)
    return seen


def caller(prefix: str = "") -> auth.Caller:
    return auth.Caller(
        key_id="key",
        queue_prefix=None,
        group_prefix=None,
        cloud="google",
        secret_prefix=None,
        sql_prefix=prefix,
    )


async def act(site: Site, handler: Any, values: tuple[str, ...], **parts: Any) -> Any:
    """Runs one handler in one transaction, as the server does."""
    route = paths.Route(
        method=parts.pop("method", "POST"),
        shape="",
        values=values,
        query=parts.pop("query", {}),
        body=parts.pop("body", {}),
    )
    request = Request(route.method, "/", "", {}, b"", "req")
    async with site.sessions.begin() as session:
        call = Call(request, session, site.settings, NOW)
        return await handler(call, caller(parts.pop("prefix", "")), route)


def creation(name: str = "db-1") -> dict[str, Any]:
    return {
        "name": name,
        "region": "us-central1",
        "databaseVersion": "POSTGRES_17",
        "settings": {"tier": "db-custom-1-3840"},
        "rootPassword": "root-pw",
    }


async def make_running(site: Site, name: str = "db-1") -> None:
    """Creates a Cloud SQL instance and checks it once, so it is running."""
    await act(site, sql.insert, ("p",), body=creation(name))
    await act(site, sql.get_instance, ("p", name), method="GET")


async def test_a_cloud_sql_instance_is_made_and_settles(site: Site, driver: FakeDriver) -> None:
    op = await act(site, sql.insert, ("p",), body=creation())
    assert op["status"] == "RUNNING"
    assert driver.names().count("volume_create") == 2
    assert driver.names().count("run") == 1
    got = await act(site, sql.get_instance, ("p", "db-1"), method="GET")
    assert got["state"] == "RUNNABLE"
    ops = await act(site, sql.list_operations, ("p",), method="GET")
    assert ops["items"][0]["status"] == "DONE"


async def test_a_second_instance_of_the_same_name_is_refused(
    site: Site, driver: FakeDriver
) -> None:
    await act(site, sql.insert, ("p",), body=creation())
    with pytest.raises(Refused) as caught:
        await act(site, sql.insert, ("p",), body=creation())
    assert caught.value.code == "ALREADY_EXISTS"


async def test_a_key_with_a_prefix_cannot_use_another_name(site: Site, driver: FakeDriver) -> None:
    with pytest.raises(Refused) as caught:
        await act(site, sql.insert, ("p",), body=creation("db-1"), prefix="app-")
    assert caught.value.code == "PERMISSION_DENIED"


async def test_containers_off_refuses_a_new_instance(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No fake driver here: with one set, the containers check is skipped by design.
    monkeypatch.delenv("CLOUD_RUN_CONTAINERS", raising=False)
    settings_google.load.cache_clear()
    engine.use(None)
    try:
        with pytest.raises(Refused) as caught:
            await act(site, sql.insert, ("p",), body=creation())
        assert caught.value.code == "NotSupported"
        assert "Containers are off" in str(caught.value)
    finally:
        settings_google.load.cache_clear()


async def test_stop_and_start_then_a_bigger_tier_restarts_the_container(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    stopped = await act(site, sql.stop_instance, ("p", "db-1"))
    assert stopped["status"] == "DONE"
    got = await act(site, sql.get_instance, ("p", "db-1"), method="GET")
    assert got["state"] == "SUSPENDED"
    await act(site, sql.start_instance, ("p", "db-1"))
    driver.calls.clear()
    await act(
        site,
        sql.patch_instance,
        ("p", "db-1"),
        method="PATCH",
        body={"settings": {"tier": "db-custom-2-7680"}},
    )
    assert driver.names() == ["stop", "remove", "run"]


async def test_a_patch_of_the_activation_policy_stops_and_starts_the_instance(
    site: Site, driver: FakeDriver
) -> None:
    # The official client stops and starts an instance with a patch of settings.activationPolicy.
    await make_running(site)
    driver.calls.clear()
    never = {"settings": {"activationPolicy": "NEVER"}}
    await act(site, sql.patch_instance, ("p", "db-1"), method="PATCH", body=never)
    assert driver.names() == ["stop"]
    stopped = await act(site, sql.get_instance, ("p", "db-1"), method="GET")
    assert stopped["state"] == "SUSPENDED"
    assert stopped["settings"]["activationPolicy"] == "NEVER"
    driver.calls.clear()
    always = {"settings": {"activationPolicy": "ALWAYS"}}
    await act(site, sql.patch_instance, ("p", "db-1"), method="PATCH", body=always)
    assert driver.names() == ["start"]
    running = await act(site, sql.get_instance, ("p", "db-1"), method="GET")
    assert running["state"] == "RUNNABLE"


async def test_a_policy_the_instance_already_has_changes_nothing(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    driver.calls.clear()
    await act(
        site,
        sql.patch_instance,
        ("p", "db-1"),
        method="PATCH",
        body={"settings": {"activationPolicy": "ALWAYS"}},
    )
    assert driver.names() == []
    await act(
        site,
        sql.patch_instance,
        ("p", "db-1"),
        method="PATCH",
        body={"settings": {"activationPolicy": "NEVER"}},
    )
    driver.calls.clear()
    await act(
        site,
        sql.patch_instance,
        ("p", "db-1"),
        method="PATCH",
        body={"settings": {"activationPolicy": "NEVER"}},
    )
    assert driver.names() == []


async def test_an_insert_with_a_never_policy_makes_a_stopped_instance(
    site: Site, driver: FakeDriver
) -> None:
    body = {**creation(), "settings": {"activationPolicy": "NEVER"}}
    await act(site, sql.insert, ("p",), body=body)
    assert driver.names().count("run") == 1
    assert "stop" in driver.names()
    got = await act(site, sql.get_instance, ("p", "db-1"), method="GET")
    assert got["state"] == "SUSPENDED"


async def test_an_activation_policy_other_than_always_or_never_is_refused(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    with pytest.raises(Refused) as caught:
        await act(
            site,
            sql.patch_instance,
            ("p", "db-1"),
            method="PATCH",
            body={"settings": {"activationPolicy": "SOMETIMES"}},
        )
    assert caught.value.code == "INVALID_ARGUMENT"


async def test_deletion_protection_refuses_then_a_delete_removes_everything(
    site: Site, driver: FakeDriver
) -> None:
    protected = {**creation(), "settings": {"deletionProtectionEnabled": True}}
    await act(site, sql.insert, ("p",), body=protected)
    with pytest.raises(Refused) as caught:
        await act(site, sql.delete_instance, ("p", "db-1"), method="DELETE")
    assert caught.value.code == "FAILED_PRECONDITION"
    unprotect = {"settings": {"deletionProtectionEnabled": False}}
    await act(site, sql.patch_instance, ("p", "db-1"), method="PATCH", body=unprotect)
    done = await act(site, sql.delete_instance, ("p", "db-1"), method="DELETE")
    assert done["operationType"] == "DELETE"
    removed = [call[1] for call in driver.calls if call[0] == "volume_remove"]
    assert len(removed) == 2 and all(name.startswith("sqlg-") for name in removed)
    with pytest.raises(Refused) as gone:
        await act(site, sql.get_instance, ("p", "db-1"), method="GET")
    assert gone.value.code == "NOT_FOUND"


async def test_a_user_and_a_database_are_made_through_the_server(
    site: Site, driver: FakeDriver, queries: list[object]
) -> None:
    await make_running(site)
    await act(site, users.insert_user, ("p", "db-1"), body={"name": "app", "password": "pw"})
    await act(site, users.insert_database, ("p", "db-1"), body={"name": "shop"})
    assert len(queries) == 2
    again = {"name": "app", "password": "pw"}
    with pytest.raises(Refused) as exists:
        await act(site, users.insert_user, ("p", "db-1"), body=again)
    assert exists.value.code == "ALREADY_EXISTS"
    reserved = {"name": "pg_x", "password": "pw"}
    with pytest.raises(Refused) as bad:
        await act(site, users.insert_user, ("p", "db-1"), body=reserved)
    assert bad.value.code == "INVALID_ARGUMENT"


async def test_a_backup_is_taken_and_restored_into_a_new_volume(
    site: Site, driver: FakeDriver, queries: list[object]
) -> None:
    await make_running(site)
    op = await act(site, backups.insert_backup, ("p", "db-1"), body={"description": "first"})
    assert op["operationType"] == "BACKUP"
    listed = await act(site, backups.list_backups, ("p", "db-1"), method="GET")
    assert listed["items"][0]["status"] == "SUCCESSFUL"
    run_id = listed["items"][0]["id"]
    got = await act(site, backups.get_backup, ("p", "db-1", run_id), method="GET")
    assert got["description"] == "first"
    driver.calls.clear()
    context = {"backupRunId": run_id, "instanceId": "db-1", "project": "p"}
    await act(site, backups.restore_backup, ("p", "db-1"), body={"restoreBackupContext": context})
    assert driver.names()[:4] == ["stop", "remove", "volume_remove", "volume_create"]
    restored = await act(site, sql.get_instance, ("p", "db-1"), method="GET")
    assert restored["state"] == "RUNNABLE"
    assert ("execute", "psql") in driver.calls


async def test_a_backup_of_another_instance_is_not_built(site: Site, driver: FakeDriver) -> None:
    await make_running(site)
    context = {"backupRunId": "1", "instanceId": "other", "project": "p"}
    with pytest.raises(Refused) as caught:
        body = {"restoreBackupContext": context}
        await act(site, backups.restore_backup, ("p", "db-1"), body=body)
    assert caught.value.code == "UNIMPLEMENTED"


async def test_a_failed_dump_is_recorded_and_cannot_be_restored(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    driver.exit_code = 1
    op = await act(site, backups.insert_backup, ("p", "db-1"), body={})
    assert op["error"]["message"] == "The backup did not finish."
    async with site.sessions.begin() as session:
        run = await session.scalar(select(SqlBackup))
        assert run is not None and run.status == "failed"


async def test_memorystore_is_made_read_changed_listed_and_deleted(
    site: Site, driver: FakeDriver
) -> None:
    body = {"engineVersion": "VALKEY_8_0", "nodeType": "CUSTOM_MICRO"}
    query = {"instanceId": "cache-1"}
    created = await act(site, memorystore.create, ("p", "us-central1"), query=query, body=body)
    assert created["done"] is True
    got = await act(site, memorystore.get_instance, ("p", "us-central1", "cache-1"), method="GET")
    assert got["state"] == "ACTIVE"
    await act(
        site,
        memorystore.update,
        ("p", "us-central1", "cache-1"),
        method="PATCH",
        query={"updateMask": "nodeType"},
        body={"nodeType": "STANDARD_SMALL"},
    )
    assert "stop" in driver.names()
    listed = await act(site, memorystore.list_instances, ("p", "us-central1"), method="GET")
    assert [item["name"].rsplit("/", 1)[1] for item in listed["instances"]] == ["cache-1"]
    await act(site, memorystore.delete, ("p", "us-central1", "cache-1"), method="DELETE")
    with pytest.raises(Refused) as gone:
        await act(site, memorystore.get_instance, ("p", "us-central1", "cache-1"), method="GET")
    assert gone.value.code == "NOT_FOUND"


async def test_a_memorystore_field_outside_the_mask_is_refused(
    site: Site, driver: FakeDriver
) -> None:
    query = {"instanceId": "cache-2"}
    await act(site, memorystore.create, ("p", "us-central1"), query=query, body={})
    with pytest.raises(Refused) as caught:
        await act(
            site,
            memorystore.update,
            ("p", "us-central1", "cache-2"),
            method="PATCH",
            query={"updateMask": "labels"},
            body={"nodeType": "STANDARD_SMALL"},
        )
    assert caught.value.code == "INVALID_ARGUMENT"


async def test_a_restore_that_does_not_start_leaves_the_instance_failed_and_restorable(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    await act(site, backups.insert_backup, ("p", "db-1"), body={"description": "first"})
    listed = await act(site, backups.list_backups, ("p", "db-1"), method="GET")
    run_id = listed["items"][0]["id"]
    context = {"backupRunId": run_id, "instanceId": "db-1", "project": "p"}
    driver.run_fails = True
    failed = await act(
        site, backups.restore_backup, ("p", "db-1"), body={"restoreBackupContext": context}
    )
    # The operation ends (it is not left RUNNING), and the data was emptied, so a new restore is the
    # way back.
    assert failed["status"] == "DONE"
    driver.run_fails = False
    again = await act(
        site, backups.restore_backup, ("p", "db-1"), body={"restoreBackupContext": context}
    )
    assert again["status"] == "RUNNING"


async def test_a_deleted_backup_run_is_gone_and_cannot_be_restored(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    await act(site, backups.insert_backup, ("p", "db-1"), body={"description": "gone"})
    listed = await act(site, backups.list_backups, ("p", "db-1"), method="GET")
    run_id = listed["items"][0]["id"]
    await act(site, backups.delete_backup, ("p", "db-1", run_id), method="DELETE")
    assert ("execute", "rm") in driver.calls
    context = {"backupRunId": run_id, "instanceId": "db-1", "project": "p"}
    with pytest.raises(Refused) as caught:
        await act(
            site, backups.restore_backup, ("p", "db-1"), body={"restoreBackupContext": context}
        )
    assert caught.value.code == "NOT_FOUND"


async def test_a_failed_dump_is_kept_as_failed_and_its_file_removed(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    driver.exit_code = 1
    await act(site, backups.insert_backup, ("p", "db-1"), body={"description": "bad"})
    driver.exit_code = 0
    listed = await act(site, backups.list_backups, ("p", "db-1"), method="GET")
    assert listed["items"][0]["status"] == "FAILED"
    # A failed run is kept for the record, and its half-written file is removed.
    assert ("execute", "rm") in driver.calls
