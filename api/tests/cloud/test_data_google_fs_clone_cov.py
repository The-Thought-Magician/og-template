"""Firestore's restore through the HTTP door, on Postgres: a backup of another project is refused as
a restore into this one, and the backup stays where it was."""

from fastapi import FastAPI
from sqlalchemy import update

from app.cloud.data.tables_firestore import FirestoreBackup

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_firestore_backup import (  # noqa: F401
    SCHEDULES,
    backups,
    backups_on,
    seed_one,
    sweep,
    tomorrow,
)


async def test_a_backup_of_another_project_is_refused_as_a_restore_here(
    google: Google, cloud: FastAPI, backups_on: None
) -> None:
    await seed_one(google)
    daily = {"retention": "604800s", "dailyRecurrence": {}}
    await google.ok("POST", SCHEDULES, daily)
    await sweep(cloud, tomorrow())
    name = (await backups(google))[0]["name"]
    other = name.replace("projects/p/", "projects/q/", 1)
    async with cloud.state.sessions.begin() as session:
        await session.execute(
            update(FirestoreBackup).where(FirestoreBackup.name == name).values(name=other)
        )
    body = {"databaseId": "restored", "backup": other}
    assert await google.refused("POST", "/v1/projects/p/databases:restore", body) == (
        "INVALID_ARGUMENT"
    )
    assert await google.refused("GET", "/v1/projects/p/databases/restored") == "NOT_FOUND"
