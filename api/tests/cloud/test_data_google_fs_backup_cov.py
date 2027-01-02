"""Firestore's backup schedules and backups through the HTTP door, on Postgres: a schedule changes
only its retention or its own kind of recurrence, a restore names a real backup, and a key with a
name prefix cannot see a backup of a database outside it."""

from fastapi import FastAPI

from app.cloud.data import google_fs_backup as backup

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_firestore_backup import (  # noqa: F401
    SCHEDULES,
    backups,
    backups_on,
    seed_one,
    sweep,
    tomorrow,
)


async def test_a_schedule_change_names_only_its_retention_or_recurrence(
    google: Google, backups_on: None
) -> None:
    await seed_one(google)
    made = await google.ok("POST", SCHEDULES, {"retention": "604800s", "dailyRecurrence": {}})
    path = f"/v1/{made['name']}"
    refused = await google.refused("PATCH", path, {"retention": "1s"}, "updateMask=name")
    assert refused == "INVALID_ARGUMENT"
    refused = await google.refused("PATCH", path, {"name": "renamed"})
    assert refused == "INVALID_ARGUMENT"
    assert (await google.ok("GET", path))["retention"] == "604800s"


async def test_a_schedule_keeps_its_kind_of_recurrence(google: Google, backups_on: None) -> None:
    await seed_one(google)
    weekly = {"retention": "604800s", "weeklyRecurrence": {"day": backup.DAYS[0]}}
    made = await google.ok("POST", SCHEDULES, weekly)
    path = f"/v1/{made['name']}"
    body = {"dailyRecurrence": {}}
    refused = await google.refused("PATCH", path, body, "updateMask=dailyRecurrence")
    assert refused == "INVALID_ARGUMENT"
    assert "dailyRecurrence" not in await google.ok("GET", path)


async def test_a_schedule_may_change_its_own_kind_of_recurrence(
    google: Google, backups_on: None
) -> None:
    await seed_one(google)
    daily = {"retention": "604800s", "dailyRecurrence": {}}
    made = await google.ok("POST", SCHEDULES, daily)
    path = f"/v1/{made['name']}"
    await google.ok("PATCH", path, {"dailyRecurrence": {}}, "updateMask=dailyRecurrence")
    assert (await google.ok("GET", path))["dailyRecurrence"] == {}


async def test_a_restore_names_a_backup_by_its_full_name(google: Google, backups_on: None) -> None:
    body = {"databaseId": "restored", "backup": "not-a-backup-name"}
    assert await google.refused("POST", "/v1/projects/p/databases:restore", body) == (
        "INVALID_ARGUMENT"
    )


async def test_a_key_with_a_prefix_cannot_see_a_backup_of_another_database(
    google: Google, limited_google: Google, cloud: FastAPI, backups_on: None
) -> None:
    await seed_one(google)
    daily = {"retention": "604800s", "dailyRecurrence": {}}
    await google.ok("POST", SCHEDULES, daily)
    await sweep(cloud, tomorrow())
    name = (await backups(google))[0]["name"]
    assert await google.ok("GET", f"/v1/{name}")
    assert await limited_google.refused("GET", f"/v1/{name}") == "NOT_FOUND"
    assert await limited_google.refused("DELETE", f"/v1/{name}") == "NOT_FOUND"
    assert await google.ok("GET", f"/v1/{name}")
