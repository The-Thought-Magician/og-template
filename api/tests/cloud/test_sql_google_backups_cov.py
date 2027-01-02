"""Cloud SQL backup runs: take, list, read, remove and restore them, through the handlers
on the test database, with the fake container driver of the handler tests.
"""

import pytest
from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.sql import google_engine as engine
from app.cloud.sql import google_sql as sql
from app.cloud.sql import google_sql_backups as backups
from app.cloud.sql.tables_google import SqlBackup, SqlInstance

from .test_sql_google_handlers import (  # noqa: F401  (the fixtures and the helpers of the handler tests)
    NOW,
    FakeDriver,
    Site,
    act,
    driver,
    make_running,
    queries,
    site,
)


async def test_a_backup_needs_a_running_instance(site: Site, driver: FakeDriver) -> None:
    await make_running(site)
    await act(site, sql.stop_instance, ("p", "db-1"))
    with pytest.raises(Refused) as caught:
        await act(site, backups.insert_backup, ("p", "db-1"), body={"description": "late"})
    assert caught.value.code == "FAILED_PRECONDITION"


async def test_a_backup_description_is_text_of_at_most_1024_characters(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    for body in ({"description": "x" * 1025}, {"description": 5}):
        with pytest.raises(Refused) as caught:
            await act(site, backups.insert_backup, ("p", "db-1"), body=body)
        assert caught.value.code == "INVALID_ARGUMENT"
    done = await act(site, backups.insert_backup, ("p", "db-1"), body={"description": "x" * 1024})
    assert done["status"] == "DONE"


async def test_a_backup_run_id_that_is_not_a_number_is_not_found(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    with pytest.raises(Refused) as caught:
        await act(site, backups.get_backup, ("p", "db-1", "abc"), method="GET")
    assert caught.value.code == "NOT_FOUND"


async def test_backup_runs_are_listed_a_page_at_a_time(site: Site, driver: FakeDriver) -> None:
    await make_running(site)
    for description in ("first", "second"):
        await act(site, backups.insert_backup, ("p", "db-1"), body={"description": description})
    first = await act(
        site, backups.list_backups, ("p", "db-1"), method="GET", query={"maxResults": "1"}
    )
    assert [item["description"] for item in first["items"]] == ["first"]
    query = {"maxResults": "1", "pageToken": first["nextPageToken"]}
    second = await act(site, backups.list_backups, ("p", "db-1"), method="GET", query=query)
    assert [item["description"] for item in second["items"]] == ["second"]
    assert "nextPageToken" not in second


async def test_a_failed_dump_cannot_be_restored(site: Site, driver: FakeDriver) -> None:
    await make_running(site)
    driver.exit_code = 1
    await act(site, backups.insert_backup, ("p", "db-1"), body={"description": "bad"})
    driver.exit_code = 0
    listed = await act(site, backups.list_backups, ("p", "db-1"), method="GET")
    context = {"backupRunId": listed["items"][0]["id"], "instanceId": "db-1", "project": "p"}
    with pytest.raises(Refused) as caught:
        await act(
            site, backups.restore_backup, ("p", "db-1"), body={"restoreBackupContext": context}
        )
    assert caught.value.code == "FAILED_PRECONDITION"
    assert "Only a successful backup" in str(caught.value)


async def test_a_backup_file_that_cannot_be_removed_keeps_its_run(
    site: Site, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_running(site)
    await act(site, backups.insert_backup, ("p", "db-1"), body={"description": "kept"})
    listed = await act(site, backups.list_backups, ("p", "db-1"), method="GET")
    run_id = listed["items"][0]["id"]
    original = driver.execute

    async def rm_fails(
        container: str, argv: list[str], env: dict[str, str] | None = None
    ) -> engine.box.ExecResult:
        if argv[0] == "rm":
            return engine.box.ExecResult(1, "")
        return await original(container, argv, env)

    monkeypatch.setattr(driver, "execute", rm_fails)
    with pytest.raises(Refused) as caught:
        await act(site, backups.delete_backup, ("p", "db-1", run_id), method="DELETE")
    assert caught.value.code == "INTERNAL"
    # The run is still there: its file was not removed, so the run is not forgotten.
    got = await act(site, backups.get_backup, ("p", "db-1", run_id), method="GET")
    assert got["status"] == "SUCCESSFUL"


async def test_a_restore_waits_for_a_server_that_is_still_starting(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    await act(site, backups.insert_backup, ("p", "db-1"), body={"description": "first"})
    listed = await act(site, backups.list_backups, ("p", "db-1"), method="GET")
    context = {"backupRunId": listed["items"][0]["id"], "instanceId": "db-1", "project": "p"}
    await act(site, sql.stop_instance, ("p", "db-1"))
    await act(site, sql.start_instance, ("p", "db-1"))
    # The server does not answer, so the instance stays starting.
    driver.exit_code = 1
    with pytest.raises(Refused) as caught:
        await act(
            site, backups.restore_backup, ("p", "db-1"), body={"restoreBackupContext": context}
        )
    assert caught.value.code == "FAILED_PRECONDITION"
    assert "still starting" in str(caught.value)


async def test_a_backup_run_still_running_shows_no_end_time(site: Site, driver: FakeDriver) -> None:
    await make_running(site)
    async with site.sessions.begin() as session:
        instance = await session.scalar(select(SqlInstance).where(SqlInstance.name == "db-1"))
        assert instance is not None
        run = SqlBackup(
            instance_id=instance.id,
            status="running",
            kind="ON_DEMAND",
            description="cut off",
            started_at=NOW,
        )
        session.add(run)
        await session.flush()
        run_id = str(run.id)
    got = await act(site, backups.get_backup, ("p", "db-1", run_id), method="GET")
    assert got["status"] == "RUNNING"
    assert got["description"] == "cut off"
    assert got["endTime"] is None
