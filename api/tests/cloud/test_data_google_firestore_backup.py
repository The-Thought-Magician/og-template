"""Firestore backups through the HTTP door, on Postgres: the schedules (one daily and one weekly
per database), the copies the sweep makes, their expiry, the list and the filter, restore and clone
into a new database, and the refusals. The sweep is called with the time it should run at."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import update

from app.cloud.data import google_fs_backup as backup
from app.cloud.data.tables_firestore import FirestoreBackup

from .data_google_support import DB, Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_pipeline import USERS, num

DAY = timedelta(days=1)
RESTORED = "projects/p/databases/restored"
DBX = "projects/p/databases/dbxx"
PROJECT_BACKUPS = "/v1/projects/p/locations/-/backups"
SCHEDULES = f"/v1/{DB}/backupSchedules"


@pytest.fixture
def backups_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FIRESTORE_BACKUPS_ENABLED", "true")


# The sweeps run at five in the morning of the next UTC day, so that the schedules made today are
# due, and the sweep of an hour later is the same day.
SLOT = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0) + DAY


def tomorrow() -> datetime:
    return SLOT + timedelta(hours=5)


async def sweep(cloud: FastAPI, when: datetime) -> None:
    async with cloud.state.sessions.begin() as session:
        await backup.sweep(session, when)


async def backups(google: Google) -> list[dict]:
    return (await google.ok("GET", PROJECT_BACKUPS))["backups"]


async def seed_one(google: Google) -> None:
    await google.ok("POST", f"/v1/{USERS}", {"fields": {"n": num(1)}}, "documentId=a")


async def test_backups_are_refused_while_they_are_off(google: Google) -> None:
    body = {"retention": "604800s", "dailyRecurrence": {}}
    assert await google.refused("POST", SCHEDULES, body) == "UNAVAILABLE"
    assert await google.refused("GET", PROJECT_BACKUPS) == "UNAVAILABLE"
    assert (
        await google.refused(
            "POST",
            "/v1/projects/p/databases:restore",
            {"databaseId": "restored", "backup": "projects/p/locations/us/backups/x"},
        )
        == "UNAVAILABLE"
    )


async def test_a_daily_schedule_makes_one_backup_a_day(
    google: Google,
    cloud: FastAPI,
    backups_on: None,
) -> None:
    await seed_one(google)
    made = await google.ok("POST", SCHEDULES, {"retention": "604800s", "dailyRecurrence": {}})
    assert made["name"].startswith(f"{DB}/backupSchedules/")
    await sweep(cloud, tomorrow())
    listed = await backups(google)
    assert len(listed) == 1
    assert listed[0]["stats"]["documentCount"] == "1"
    assert listed[0]["state"] == "READY"
    got = await google.ok("GET", f"/v1/{listed[0]['name']}")
    assert got["name"] == listed[0]["name"]
    await sweep(cloud, tomorrow() + timedelta(hours=1))
    assert len(await backups(google)) == 1


async def test_a_weekly_schedule_makes_its_backup_only_on_its_day(
    google: Google,
    cloud: FastAPI,
    backups_on: None,
) -> None:
    await seed_one(google)
    day = backup.DAYS[SLOT.weekday()]
    await google.ok("POST", SCHEDULES, {"retention": "604800s", "weeklyRecurrence": {"day": day}})
    await sweep(cloud, tomorrow() + DAY)
    assert await backups(google) == []
    await sweep(cloud, tomorrow())
    assert len(await backups(google)) == 1


async def test_the_schedule_refusals(google: Google, backups_on: None) -> None:
    daily = {"retention": "604800s", "dailyRecurrence": {}}
    await google.ok("POST", SCHEDULES, daily)
    assert await google.refused("POST", SCHEDULES, daily) == "ALREADY_EXISTS"
    assert (
        await google.refused(
            "POST",
            SCHEDULES,
            {
                "retention": "604800s",
                "dailyRecurrence": {},
                "weeklyRecurrence": {"day": "MONDAY"},
            },
        )
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused(
            "POST",
            SCHEDULES,
            {
                "retention": "abc",
                "weeklyRecurrence": {"day": "MONDAY"},
            },
        )
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused(
            "POST",
            SCHEDULES,
            {
                "retention": "9999999999s",
                "weeklyRecurrence": {"day": "MONDAY"},
            },
        )
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused(
            "POST",
            SCHEDULES,
            {
                "retention": "60s",
                "weeklyRecurrence": {"day": "DAY_OF_WEEK_UNSPECIFIED"},
            },
        )
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused(
            "POST",
            "/v1/projects/p/databases/nope/backupSchedules",
            {
                "retention": "60s",
                "weeklyRecurrence": {"day": "MONDAY"},
            },
        )
        == "NOT_FOUND"
    )


async def test_a_schedule_is_read_changed_listed_and_deleted(
    google: Google,
    cloud: FastAPI,
    backups_on: None,
) -> None:
    await seed_one(google)
    made = await google.ok("POST", SCHEDULES, {"retention": "604800s", "dailyRecurrence": {}})
    name = made["name"]
    assert (await google.ok("GET", f"/v1/{name}"))["retention"] == "604800s"
    assert len((await google.ok("GET", SCHEDULES))["backupSchedules"]) == 1
    changed = await google.ok(
        "PATCH", f"/v1/{name}", {"retention": "86400s"}, "updateMask=retention"
    )
    assert changed["retention"] == "86400s"
    assert (
        await google.refused(
            "PATCH",
            f"/v1/{name}",
            {"weeklyRecurrence": {"day": "MONDAY"}},
            "updateMask=weeklyRecurrence",
        )
        == "INVALID_ARGUMENT"
    )
    await sweep(cloud, tomorrow())
    await google.ok("DELETE", f"/v1/{name}")
    assert await google.refused("GET", f"/v1/{name}") == "NOT_FOUND"
    assert len(await backups(google)) == 1


async def test_an_expired_backup_is_removed_by_the_sweep(
    google: Google,
    cloud: FastAPI,
    backups_on: None,
) -> None:
    await seed_one(google)
    await google.ok("POST", SCHEDULES, {"retention": "604800s", "dailyRecurrence": {}})
    await sweep(cloud, tomorrow())
    first = (await backups(google))[0]["name"]
    await sweep(cloud, tomorrow() + 8 * DAY)
    names = [row["name"] for row in await backups(google)]
    assert first not in names
    assert len(names) == 1


async def test_a_database_above_the_document_limit_is_not_copied(
    google: Google,
    cloud: FastAPI,
    backups_on: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FIRESTORE_BACKUP_DOCUMENT_LIMIT", "1")
    await seed_one(google)
    await google.ok("POST", f"/v1/{USERS}", {"fields": {"n": num(2)}}, "documentId=b")
    await google.ok("POST", SCHEDULES, {"retention": "604800s", "dailyRecurrence": {}})
    await sweep(cloud, tomorrow())
    assert await backups(google) == []


async def test_the_list_filters_and_the_location(
    google: Google,
    cloud: FastAPI,
    backups_on: None,
) -> None:
    await google.ok("POST", "/v1/projects/p/databases", {"locationId": "us"}, "databaseId=dbxx")
    uid = (await google.ok("GET", f"/v1/{DBX}"))["uid"]
    await google.ok(
        "POST", f"/v1/{DBX}/backupSchedules", {"retention": "604800s", "dailyRecurrence": {}}
    )
    await sweep(cloud, tomorrow())
    by_uid = await google.ok("GET", PROJECT_BACKUPS, query=f"filter=database_uid%20%3D%20{uid}")
    assert len(by_uid["backups"]) == 1
    in_us = await google.ok("GET", "/v1/projects/p/locations/us/backups")
    assert len(in_us["backups"]) == 1
    nowhere = await google.ok("GET", "/v1/projects/p/locations/eu/backups")
    assert nowhere["backups"] == []
    assert await google.refused("GET", PROJECT_BACKUPS, query="filter=state%20%3D%20READY") == (
        "INVALID_ARGUMENT"
    )
    assert await google.refused("GET", "/v1/projects/p/databases/x/backups") == "NOT_FOUND"


async def test_restore_copies_the_documents_and_the_settings(
    google: Google,
    cloud: FastAPI,
    backups_on: None,
) -> None:
    await seed_one(google)
    await google.ok("POST", SCHEDULES, {"retention": "604800s", "dailyRecurrence": {}})
    await sweep(cloud, tomorrow())
    name = (await backups(google))[0]["name"]
    done = await google.ok(
        "POST", "/v1/projects/p/databases:restore", {"databaseId": "restored", "backup": name}
    )
    assert done["done"] is True
    copied = await google.ok("GET", f"/v1/{RESTORED}/documents/users/a")
    assert copied["fields"]["n"] == num(1)
    database = await google.ok("GET", f"/v1/{RESTORED}")
    assert database["sourceInfo"]["backup"]["backup"] == name
    assert (
        await google.refused(
            "POST", "/v1/projects/p/databases:restore", {"databaseId": "restored", "backup": name}
        )
        == "ALREADY_EXISTS"
    )
    assert (
        await google.refused(
            "POST", "/v1/projects/p/databases:restore", {"databaseId": "BAD ID", "backup": name}
        )
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused(
            "POST",
            "/v1/projects/p/databases:restore",
            {"databaseId": "again", "backup": "projects/p/locations/us/backups/none"},
        )
        == "NOT_FOUND"
    )
    assert (
        await google.refused(
            "POST",
            "/v1/projects/p/databases:restore",
            {
                "databaseId": "other",
                "backup": name,
                "encryptionConfig": {"customerManagedEncryption": {}},
            },
        )
        == "UNIMPLEMENTED"
    )


async def test_a_restore_of_an_expired_backup_is_refused(
    google: Google,
    cloud: FastAPI,
    backups_on: None,
) -> None:
    await seed_one(google)
    await google.ok("POST", SCHEDULES, {"retention": "604800s", "dailyRecurrence": {}})
    await sweep(cloud, tomorrow())
    name = (await backups(google))[0]["name"]
    async with cloud.state.sessions.begin() as session:
        await session.execute(
            update(FirestoreBackup)
            .where(FirestoreBackup.name == name)
            .values(expire_time=datetime(2000, 1, 1, tzinfo=UTC))
        )
    assert (
        await google.refused(
            "POST", "/v1/projects/p/databases:restore", {"databaseId": "late", "backup": name}
        )
        == "FAILED_PRECONDITION"
    )


async def test_a_clone_needs_a_kept_snapshot_time(
    google: Google,
    cloud: FastAPI,
    backups_on: None,
) -> None:
    await seed_one(google)
    await google.ok("POST", SCHEDULES, {"retention": "604800s", "dailyRecurrence": {}})
    await sweep(cloud, tomorrow())
    snapshot = (await backups(google))[0]["snapshotTime"]
    done = await google.ok(
        "POST",
        "/v1/projects/p/databases:clone",
        {"databaseId": "cloned", "pitrSnapshot": {"database": DB, "snapshotTime": snapshot}},
    )
    assert done["response"]["name"] == "projects/p/databases/cloned"
    assert (await google.ok("GET", "/v1/projects/p/databases/cloned/documents/users/a"))["fields"][
        "n"
    ] == num(1)
    assert (
        await google.refused(
            "POST",
            "/v1/projects/p/databases:clone",
            {
                "databaseId": "other",
                "pitrSnapshot": {"database": DB, "snapshotTime": "2001-01-01T00:00:00Z"},
            },
        )
        == "FAILED_PRECONDITION"
    )
    assert await google.refused(
        "POST",
        "/v1/projects/p/databases:clone",
        {
            "databaseId": "elsewhere",
            "pitrSnapshot": {
                "database": "projects/q/databases/(default)",
                "snapshotTime": snapshot,
            },
        },
    ) == ("INVALID_ARGUMENT")


async def test_a_backup_can_be_read_and_deleted(
    google: Google,
    cloud: FastAPI,
    backups_on: None,
) -> None:
    await seed_one(google)
    await google.ok("POST", SCHEDULES, {"retention": "604800s", "dailyRecurrence": {}})
    await sweep(cloud, tomorrow())
    name = (await backups(google))[0]["name"]
    await google.ok("DELETE", f"/v1/{name}")
    assert await google.refused("GET", f"/v1/{name}") == "NOT_FOUND"
    assert await google.refused("DELETE", f"/v1/{name}") == "NOT_FOUND"
    assert await google.refused("GET", "/v1/projects/p/locations/us/backups/x") == "NOT_FOUND"


async def test_a_key_with_a_prefix_sees_only_its_own_backups(
    google: Google,
    limited_google: Google,
    cloud: FastAPI,
    backups_on: None,
) -> None:
    await seed_one(google)
    await google.ok("POST", SCHEDULES, {"retention": "604800s", "dailyRecurrence": {}})
    await sweep(cloud, tomorrow())
    name = (await backups(google))[0]["name"]
    assert (
        await limited_google.refused(
            "POST", SCHEDULES, {"retention": "60s", "weeklyRecurrence": {"day": "MONDAY"}}
        )
        == "PERMISSION_DENIED"
    )
    assert await limited_google.refused("GET", f"/v1/{name}") == "NOT_FOUND"
    assert (await limited_google.ok("GET", PROJECT_BACKUPS))["backups"] == []


async def test_deleting_a_database_removes_its_schedules_and_keeps_its_backups(
    google: Google,
    cloud: FastAPI,
    backups_on: None,
) -> None:
    await google.ok("POST", "/v1/projects/p/databases", {"locationId": "us"}, "databaseId=dbxx")
    await google.ok(
        "POST", f"/v1/{DBX}/backupSchedules", {"retention": "604800s", "dailyRecurrence": {}}
    )
    await sweep(cloud, tomorrow())
    await google.ok("DELETE", f"/v1/{DBX}")
    assert (await google.ok("GET", f"/v1/{DBX}/backupSchedules"))["backupSchedules"] == []
    assert len(await backups(google)) == 1
