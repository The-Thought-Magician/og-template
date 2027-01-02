"""Cloud SQL instances, their changes, tiers, flags and operations, through the handlers on the test
database, with the fake container driver of the handler tests.

Each test says what must hold; the handlers are the same ones the server calls.
"""

from collections.abc import Iterator

import pytest

from app.cloud.call import Refused
from app.cloud.sql import google_engine as engine
from app.cloud.sql import google_sql as sql
from app.cloud.sql import google_sql_backups as backups
from app.cloud.sql import google_tiers as tiers
from app.cloud.sql import settings_google

from .test_sql_google_handlers import (  # noqa: F401  (the fixtures and the helpers of the handler tests)
    FakeDriver,
    Site,
    act,
    creation,
    driver,
    make_running,
    site,
)


@pytest.fixture
def one_instance(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A project that may hold one instance: a second create is refused."""
    monkeypatch.setenv("GOOGLE_SQL_MAX_INSTANCES", "1")
    settings_google.load.cache_clear()
    yield
    settings_google.load.cache_clear()


async def test_a_key_sees_only_the_instances_of_its_prefix(site: Site, driver: FakeDriver) -> None:
    await act(site, sql.insert, ("p",), body=creation("app-1"))
    await act(site, sql.insert, ("p",), body=creation("web-1"))
    mine = await act(site, sql.list_instances, ("p",), method="GET", prefix="app-")
    assert [item["name"] for item in mine["items"]] == ["app-1"]
    nothing = await act(site, sql.list_instances, ("p",), method="GET", prefix=None)
    assert nothing["items"] == []
    everything = await act(site, sql.list_instances, ("p",), method="GET")
    assert [item["name"] for item in everything["items"]] == ["app-1", "web-1"]


async def test_instances_are_listed_two_at_a_time_in_name_order(
    site: Site, driver: FakeDriver
) -> None:
    for name in ("a-1", "a-2", "a-3"):
        await act(site, sql.insert, ("p",), body=creation(name))
    first = await act(site, sql.list_instances, ("p",), method="GET", query={"maxResults": "2"})
    assert [item["name"] for item in first["items"]] == ["a-1", "a-2"]
    query = {"maxResults": "2", "pageToken": first["nextPageToken"]}
    second = await act(site, sql.list_instances, ("p",), method="GET", query=query)
    assert [item["name"] for item in second["items"]] == ["a-3"]
    assert "nextPageToken" not in second


async def test_a_project_at_its_instance_limit_refuses_another_instance(
    site: Site, driver: FakeDriver, one_instance: None
) -> None:
    await act(site, sql.insert, ("p",), body=creation("app-1"))
    with pytest.raises(Refused) as caught:
        await act(site, sql.insert, ("p",), body=creation("app-2"))
    assert caught.value.code == "RESOURCE_EXHAUSTED"


async def test_a_patch_that_repeats_the_name_keeps_the_settings_and_the_container(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    driver.calls.clear()
    op = await act(site, sql.patch_instance, ("p", "db-1"), method="PATCH", body={"name": "db-1"})
    assert op["status"] == "DONE"
    assert driver.names() == []
    got = await act(site, sql.get_instance, ("p", "db-1"), method="GET")
    assert got["settings"]["tier"] == "db-custom-1-3840"


async def test_a_patch_cannot_change_the_name_of_an_instance(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    with pytest.raises(Refused) as caught:
        await act(site, sql.patch_instance, ("p", "db-1"), method="PATCH", body={"name": "db-2"})
    assert caught.value.code == "INVALID_ARGUMENT"
    assert "cannot change after the insert" in str(caught.value)


async def test_settings_sent_in_a_patch_must_be_an_object(site: Site, driver: FakeDriver) -> None:
    await make_running(site)
    with pytest.raises(Refused) as caught:
        await act(site, sql.patch_instance, ("p", "db-1"), method="PATCH", body={"settings": "big"})
    assert caught.value.code == "INVALID_ARGUMENT"


async def test_a_data_disk_can_grow_but_never_shrink(site: Site, driver: FakeDriver) -> None:
    grown = {**creation(), "settings": {"tier": "db-custom-1-3840", "dataDiskSizeGb": 20}}
    await act(site, sql.insert, ("p",), body=grown)
    with pytest.raises(Refused) as caught:
        await act(
            site,
            sql.patch_instance,
            ("p", "db-1"),
            method="PATCH",
            body={"settings": {"dataDiskSizeGb": 10}},
        )
    assert caught.value.code == "INVALID_ARGUMENT"
    assert "only grow" in str(caught.value)
    await act(
        site,
        sql.patch_instance,
        ("p", "db-1"),
        method="PATCH",
        body={"settings": {"dataDiskSizeGb": 30}},
    )
    got = await act(site, sql.get_instance, ("p", "db-1"), method="GET")
    assert got["settings"]["dataDiskSizeGb"] == "30"


async def test_a_full_replace_sets_the_settings_it_does_not_send_to_the_defaults(
    site: Site, driver: FakeDriver
) -> None:
    bigger = {**creation(), "settings": {"tier": "db-custom-2-7680"}}
    await act(site, sql.insert, ("p",), body=bigger)
    await act(site, sql.get_instance, ("p", "db-1"), method="GET")
    driver.calls.clear()
    op = await act(site, sql.update_instance, ("p", "db-1"), method="PUT", body={})
    assert op["status"] == "DONE"
    # A changed tier makes a new container, and the instance was running, so it runs again.
    assert driver.names() == ["stop", "remove", "run"]
    got = await act(site, sql.get_instance, ("p", "db-1"), method="GET")
    assert got["settings"]["tier"] == "db-f1-micro"
    assert got["state"] == "RUNNABLE"


async def test_a_running_instance_cannot_start_and_a_stopped_one_cannot_stop_again(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    with pytest.raises(Refused) as running:
        await act(site, sql.start_instance, ("p", "db-1"))
    assert running.value.code == "FAILED_PRECONDITION"
    await act(site, sql.stop_instance, ("p", "db-1"))
    with pytest.raises(Refused) as stopped:
        await act(site, sql.stop_instance, ("p", "db-1"))
    assert stopped.value.code == "FAILED_PRECONDITION"


async def test_a_restart_stops_and_starts_the_container_and_needs_a_running_instance(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    driver.calls.clear()
    op = await act(site, sql.restart_instance, ("p", "db-1"))
    assert op["operationType"] == "RESTART"
    assert driver.names() == ["stop", "start"]
    await act(site, sql.stop_instance, ("p", "db-1"))
    with pytest.raises(Refused) as caught:
        await act(site, sql.restart_instance, ("p", "db-1"))
    assert caught.value.code == "FAILED_PRECONDITION"


async def test_connect_settings_give_the_local_address_of_a_running_instance(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    got = await act(site, sql.connect_settings, ("p", "db-1"), method="GET")
    assert got["ipAddresses"] == [{"type": "PRIMARY", "ipAddress": "127.0.0.1"}]
    assert got["connectionName"] == "p:us-central1:db-1"


async def test_tiers_are_listed_by_name(site: Site, driver: FakeDriver) -> None:
    got = await act(site, sql.list_tiers, ("p",), method="GET")
    assert got["kind"] == "sql#tiersList"
    assert [item["tier"] for item in got["items"]] == sorted(tiers.TIERS)


async def test_flags_of_an_unbuilt_version_are_refused_and_the_served_ones_are_listed(
    site: Site, driver: FakeDriver
) -> None:
    with pytest.raises(Refused) as caught:
        await act(
            site, sql.list_flags, ("p",), method="GET", query={"databaseVersion": "POSTGRES_9_6"}
        )
    assert caught.value.code == "UNIMPLEMENTED"
    served = await act(
        site, sql.list_flags, ("p",), method="GET", query={"databaseVersion": "POSTGRES_17"}
    )
    assert [item["name"] for item in served["items"]] == sorted(tiers.FLAGS)
    anyversion = await act(site, sql.list_flags, ("p",), method="GET")
    assert [item["name"] for item in anyversion["items"]] == sorted(tiers.FLAGS)


async def test_an_operation_is_read_by_its_own_key_and_only_when_it_exists(
    site: Site, driver: FakeDriver
) -> None:
    made = await act(site, sql.insert, ("p",), body=creation("app-1"))
    got = await act(site, sql.get_operation, ("p", made["name"]), method="GET")
    assert got["operationType"] == "CREATE"
    assert got["status"] == "DONE"
    with pytest.raises(Refused) as other:
        await act(site, sql.get_operation, ("p", made["name"]), method="GET", prefix="web-")
    assert other.value.code == "NOT_FOUND"
    with pytest.raises(Refused) as missing:
        await act(site, sql.get_operation, ("p", "no-such-op"), method="GET")
    assert missing.value.code == "NOT_FOUND"


async def test_a_done_operation_cannot_be_cancelled(site: Site, driver: FakeDriver) -> None:
    made = await act(site, sql.insert, ("p",), body=creation())
    await act(site, sql.get_operation, ("p", made["name"]), method="GET")
    with pytest.raises(Refused) as caught:
        await act(site, sql.cancel_operation, ("p", made["name"]))
    assert caught.value.code == "FAILED_PRECONDITION"
    assert "already done" in str(caught.value)


async def test_a_running_operation_cannot_be_cancelled_while_its_server_is_starting(
    site: Site, driver: FakeDriver
) -> None:
    made = await act(site, sql.insert, ("p",), body=creation())
    # The server does not answer, so the instance stays starting and its operation keeps running.
    driver.exit_code = 1
    got = await act(site, sql.get_operation, ("p", made["name"]), method="GET")
    assert got["status"] == "RUNNING"
    with pytest.raises(Refused) as caught:
        await act(site, sql.cancel_operation, ("p", made["name"]))
    assert caught.value.code == "FAILED_PRECONDITION"
    assert "cannot be cancelled" in str(caught.value)


async def test_an_operation_of_a_deleted_instance_is_done(site: Site, driver: FakeDriver) -> None:
    made = await act(site, sql.insert, ("p",), body=creation())
    await act(site, sql.delete_instance, ("p", "db-1"), method="DELETE")
    got = await act(site, sql.get_operation, ("p", made["name"]), method="GET")
    assert got["status"] == "DONE"


async def test_an_operation_of_an_instance_that_failed_fails_with_the_instance_error(
    site: Site, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_running(site)
    await act(site, backups.insert_backup, ("p", "db-1"), body={"description": "first"})
    listed = await act(site, backups.list_backups, ("p", "db-1"), method="GET")
    context = {"backupRunId": listed["items"][0]["id"], "instanceId": "db-1", "project": "p"}
    original = driver.execute

    async def psql_fails(
        container: str, argv: list[str], env: dict[str, str] | None = None
    ) -> engine.box.ExecResult:
        if argv[0] == "psql":
            return engine.box.ExecResult(1, "")
        return await original(container, argv, env)

    # The server answers its health check, but the restore's load of the dump fails.
    monkeypatch.setattr(driver, "execute", psql_fails)
    restore = await act(
        site, backups.restore_backup, ("p", "db-1"), body={"restoreBackupContext": context}
    )
    got = await act(site, sql.get_operation, ("p", restore["name"]), method="GET")
    assert got["status"] == "DONE"
    assert got["error"]["message"] == "The restore did not finish."


async def test_operations_are_listed_by_key_prefix_instance_and_page(
    site: Site, driver: FakeDriver
) -> None:
    await act(site, sql.insert, ("p",), body=creation("app-1"))
    await act(site, sql.insert, ("p",), body=creation("web-1"))
    none = await act(site, sql.list_operations, ("p",), method="GET", prefix=None)
    assert none["items"] == []
    mine = await act(site, sql.list_operations, ("p",), method="GET", prefix="app-")
    assert [item["targetId"] for item in mine["items"]] == ["app-1"]
    web = await act(site, sql.list_operations, ("p",), method="GET", query={"instance": "web-1"})
    assert [item["targetId"] for item in web["items"]] == ["web-1"]
    first = await act(site, sql.list_operations, ("p",), method="GET", query={"maxResults": "1"})
    assert len(first["items"]) == 1
    query = {"maxResults": "1", "pageToken": first["nextPageToken"]}
    second = await act(site, sql.list_operations, ("p",), method="GET", query=query)
    assert len(second["items"]) == 1
    assert second["items"][0]["name"] != first["items"][0]["name"]
