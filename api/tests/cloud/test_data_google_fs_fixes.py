"""Firestore's admin, backup and clone calls, through the HTTP door, on Postgres: the fixes of the
third round (the protection settings a PATCH could not set, the etag of a database, the page and
list limits, the backup list that matched other projects, restore and clone outside a key's prefix,
a date that does not exist, the index limit across groups, and the path that names the database and
the document rather than the query), and the refusals that had no test."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI

from app.cloud.data import google_fs_indexes as fs_indexes
from app.cloud.data import google_names as n
from app.cloud.data.tables_firestore import FirestoreBackup

from .data_google_support import DB, Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_pipeline import USERS, num

PROJECT = "projects/p"
DB_APP = f"{PROJECT}/databases/app-one"
BACKUP = f"{PROJECT}/locations/us/backups"
ASC_DESC = {
    "queryScope": "COLLECTION",
    "fields": [{"fieldPath": "a", "order": "ASCENDING"}],
}


@pytest.fixture
def backups_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FIRESTORE_BACKUPS_ENABLED", "true")


async def make_db(google: Google, database_id: str = "app-one") -> dict:
    body = {"locationId": "nam5", "type": "FIRESTORE_NATIVE"}
    operation = await google.ok(
        "POST", f"/v1/{PROJECT}/databases", body, f"databaseId={database_id}"
    )
    return operation["response"]


async def insert_backup(cloud: FastAPI, name: str, database: str) -> None:
    """A kept backup written straight to the table, so that the list and restore can be tried."""
    now = datetime.now(UTC)
    async with cloud.state.sessions.begin() as session:
        session.add(
            FirestoreBackup(
                name=name,
                database=database,
                database_uid="uid-1",
                location="us",
                state="READY",
                schedule_id="s1",
                snapshot_time=now,
                expire_time=now + timedelta(days=7),
                document_count=0,
                index_count=0,
                size_bytes=0,
                body={
                    "database": {"locationId": "us", "type": "FIRESTORE_NATIVE"},
                    "retention": "604800s",
                },
            )
        )


async def test_patch_sets_point_in_time_recovery_and_refuses_an_unknown_value(
    google: Google,
) -> None:
    await make_db(google)
    setting = "pointInTimeRecoveryEnablement"
    body = {setting: "POINT_IN_TIME_RECOVERY_ENABLED"}
    patched = await google.ok("PATCH", f"/v1/{DB_APP}", body, f"updateMask={setting}")
    assert patched["response"][setting] == "POINT_IN_TIME_RECOVERY_ENABLED"
    assert (
        await google.refused(
            "PATCH", f"/v1/{DB_APP}", {setting: "SOMETIMES"}, f"updateMask={setting}"
        )
        == "INVALID_ARGUMENT"
    )


async def test_a_patch_or_delete_with_an_old_etag_is_refused(google: Google) -> None:
    await make_db(google)
    body = {"etag": "not-the-etag", "deleteProtectionState": "DELETE_PROTECTION_ENABLED"}
    assert (
        await google.refused("PATCH", f"/v1/{DB_APP}", body, "updateMask=deleteProtectionState")
        == "ABORTED"
    )
    assert await google.refused("DELETE", f"/v1/{DB_APP}", None, "etag=not-the-etag") == "ABORTED"


async def test_a_patch_names_a_mask_of_allowed_settings_only(google: Google) -> None:
    await make_db(google)
    assert (
        await google.refused(
            "PATCH", f"/v1/{DB_APP}", {"locationId": "eur3"}, "updateMask=locationId"
        )
        == "INVALID_ARGUMENT"
    )
    assert await google.refused("PATCH", f"/v1/{DB_APP}", {"locationId": "eur3"}) == (
        "INVALID_ARGUMENT"
    )


async def test_a_database_of_another_kind_or_edition_is_refused(google: Google) -> None:
    datastore = {"locationId": "nam5", "type": "DATASTORE_MODE"}
    enterprise = {"locationId": "nam5", "databaseEdition": "ENTERPRISE"}
    assert (
        await google.refused("POST", f"/v1/{PROJECT}/databases", datastore, "databaseId=ds-one")
        == "UNIMPLEMENTED"
    )
    assert (
        await google.refused("POST", f"/v1/{PROJECT}/databases", enterprise, "databaseId=ee-one")
        == "UNIMPLEMENTED"
    )


async def test_list_calls_refuse_a_bad_page_size_and_token(google: Google) -> None:
    assert await google.refused("GET", f"/v1/{DB}/operations", None, "pageSize=many") == (
        "INVALID_ARGUMENT"
    )
    assert await google.refused("GET", f"/v1/{DB}/operations", None, "pageToken=/w==") == (
        "INVALID_ARGUMENT"
    )


async def test_a_list_past_the_limit_is_refused_not_cut_short(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(n, "MAX_LIST", 1)
    await make_db(google, "app-one")
    await make_db(google, "app-two")
    assert await google.refused("GET", f"/v1/{PROJECT}/databases") == "RESOURCE_EXHAUSTED"


async def test_a_bulk_delete_names_at_most_the_list_limit(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(n, "MAX_LIST", 1)
    body = {"collectionIds": ["a", "b"]}
    assert await google.refused("POST", f"/v1/{DB}:bulkDeleteDocuments", body) == (
        "RESOURCE_EXHAUSTED"
    )


async def test_a_bulk_delete_by_namespace_is_refused(google: Google) -> None:
    body = {"namespaceIds": ["x"]}
    assert await google.refused("POST", f"/v1/{DB}:bulkDeleteDocuments", body) == ("UNIMPLEMENTED")


async def test_the_backup_list_matches_only_its_own_project(
    google: Google, cloud: FastAPI, backups_on: None
) -> None:
    await insert_backup(cloud, f"{BACKUP}/b1", DB)
    own = await google.ok("GET", f"/v1/{PROJECT}/locations/-/backups")
    assert [row["name"] for row in own["backups"]] == [f"{BACKUP}/b1"]
    # An underscore is a single-character pattern in SQL LIKE; it must not match project p.
    wild = await google.ok("GET", "/v1/projects/_/locations/-/backups")
    assert wild["backups"] == []


async def test_a_restore_refuses_a_backup_of_another_prefix(
    limited_google: Google, cloud: FastAPI, backups_on: None
) -> None:
    name = f"{BACKUP}/secret1"
    await insert_backup(cloud, name, f"{PROJECT}/databases/secret")
    body = {"databaseId": "app-copy", "backup": name}
    assert await limited_google.refused("POST", f"/v1/{PROJECT}/databases:restore", body) == (
        "NOT_FOUND"
    )


async def test_a_clone_refuses_a_date_that_does_not_exist(google: Google, backups_on: None) -> None:
    body = {
        "databaseId": "copy-one",
        "pitrSnapshot": {"database": DB, "snapshotTime": "2026-13-01T00:00:00Z"},
    }
    assert await google.refused("POST", f"/v1/{PROJECT}/databases:clone", body) == (
        "INVALID_ARGUMENT"
    )


async def test_the_index_limit_counts_every_group_of_a_database(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fs_indexes, "MAX_INDEXES", 1)
    await google.ok("POST", f"/v1/{DB}/collectionGroups/users/indexes", ASC_DESC)
    assert (
        await google.refused("POST", f"/v1/{DB}/collectionGroups/orders/indexes", ASC_DESC)
        == "RESOURCE_EXHAUSTED"
    )


async def test_the_path_names_the_parent_not_the_query(google: Google) -> None:
    await make_db(google)
    listed = await google.ok("GET", f"/v1/{PROJECT}/databases", None, "parent=projects/other")
    names = [db["name"] for db in listed["databases"]]
    assert names and all(name.startswith(f"{PROJECT}/databases/") for name in names)
    assert DB in names


async def test_the_path_names_the_document_not_the_query(google: Google) -> None:
    await google.ok("POST", f"/v1/{USERS}", {"fields": {"n": num(1)}}, "documentId=a")
    got = await google.ok("GET", f"/v1/{USERS}/a", None, f"name={USERS}/zz")
    assert got["name"].endswith("/users/a")
