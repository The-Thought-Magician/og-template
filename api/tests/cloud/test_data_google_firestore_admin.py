"""Firestore's admin calls through the HTTP door, on Postgres: databases, composite indexes, field
settings (TTL and indexing), long-running operations, the TTL sweep, and the refused admin calls."""

from datetime import UTC, datetime

import pytest
from fastapi import FastAPI

from app.cloud.data import google_fs_indexes as fs_indexes

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401

PROJECT = "projects/p"
DB_APP = f"{PROJECT}/databases/app-one"
DEFAULT = f"{PROJECT}/databases/(default)"
GROUP = f"{DEFAULT}/collectionGroups/users"
INDEXES = f"/v1/{GROUP}/indexes"
FIELDS = f"/v1/{GROUP}/fields"

ASC_DESC = {
    "queryScope": "COLLECTION",
    "fields": [
        {"fieldPath": "a", "order": "ASCENDING"},
        {"fieldPath": "b", "order": "DESCENDING"},
    ],
}


async def make_db(google: Google, database_id: str = "app-one", **extra: object) -> dict:
    body = {"locationId": "nam5", "type": "FIRESTORE_NATIVE"} | extra
    operation = await google.ok(
        "POST", f"/v1/{PROJECT}/databases", body, f"databaseId={database_id}"
    )
    assert operation["done"] is True
    return operation["response"]


async def test_create_get_list_and_patch_a_database(google: Google) -> None:
    made = await make_db(google)
    assert made["name"] == DB_APP
    assert made["locationId"] == "nam5"
    assert made["deleteProtectionState"] == "DELETE_PROTECTION_DISABLED"
    got = await google.ok("GET", f"/v1/{DB_APP}")
    assert got["uid"] == made["uid"]
    listed = await google.ok("GET", f"/v1/{PROJECT}/databases")
    names = [db["name"] for db in listed["databases"]]
    assert DB_APP in names and DEFAULT in names
    patched = await google.ok(
        "PATCH",
        f"/v1/{DB_APP}",
        {"deleteProtectionState": "DELETE_PROTECTION_ENABLED"},
        "updateMask=deleteProtectionState",
    )
    assert patched["done"] is True
    assert patched["response"]["deleteProtectionState"] == "DELETE_PROTECTION_ENABLED"


async def test_default_database_is_always_there(google: Google) -> None:
    got = await google.ok("GET", f"/v1/{DEFAULT}")
    assert got["name"] == DEFAULT
    assert got["type"] == "FIRESTORE_NATIVE"


async def test_database_refusals(google: Google) -> None:
    await make_db(google)
    again = await google.refused(
        "POST", f"/v1/{PROJECT}/databases", {"locationId": "nam5"}, "databaseId=app-one"
    )
    assert again == "ALREADY_EXISTS"
    assert (
        await google.refused("POST", f"/v1/{PROJECT}/databases", {}, "databaseId=app-two")
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused(
            "POST", f"/v1/{PROJECT}/databases", {"locationId": "nam5"}, "databaseId=BAD_ID"
        )
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused(
            "POST",
            f"/v1/{PROJECT}/databases",
            {"locationId": "nam5", "type": "DATASTORE_MODE"},
            "databaseId=app-three",
        )
        == "UNIMPLEMENTED"
    )
    assert (
        await google.refused(
            "POST",
            f"/v1/{PROJECT}/databases",
            {"locationId": "nam5", "databaseEdition": "ENTERPRISE"},
            "databaseId=app-four",
        )
        == "UNIMPLEMENTED"
    )
    assert (
        await google.refused(
            "PATCH", f"/v1/{DB_APP}", {"locationId": "eur3"}, "updateMask=locationId"
        )
        == "INVALID_ARGUMENT"
    )
    assert await google.refused("GET", f"/v1/{PROJECT}/databases/app-missing") == "NOT_FOUND"


async def test_delete_is_refused_while_protected_then_allowed(google: Google) -> None:
    await make_db(google, deleteProtectionState="DELETE_PROTECTION_ENABLED")
    assert await google.refused("DELETE", f"/v1/{DB_APP}") == "FAILED_PRECONDITION"
    await google.ok(
        "PATCH",
        f"/v1/{DB_APP}",
        {"deleteProtectionState": "DELETE_PROTECTION_DISABLED"},
        "updateMask=deleteProtectionState",
    )
    removed = await google.ok("DELETE", f"/v1/{DB_APP}")
    assert removed["done"] is True
    assert await google.refused("GET", f"/v1/{DB_APP}") == "NOT_FOUND"


async def test_delete_removes_the_documents_of_the_database(google: Google) -> None:
    await make_db(google)
    await google.ok("POST", f"/v1/{DB_APP}/documents/users", {"fields": {}}, "documentId=gone")
    await google.ok("DELETE", f"/v1/{DB_APP}")
    await make_db(google)
    assert await google.refused("GET", f"/v1/{DB_APP}/documents/users/gone") == "NOT_FOUND"


async def test_bulk_delete_documents_of_one_collection(google: Google) -> None:
    await make_db(google)
    for doc in ("a", "b"):
        await google.ok(
            "POST", f"/v1/{DB_APP}/documents/users", {"fields": {}}, f"documentId={doc}"
        )
    await google.ok("POST", f"/v1/{DB_APP}/documents/pets", {"fields": {}}, "documentId=rex")
    operation = await google.ok(
        "POST", f"/v1/{DB_APP}:bulkDeleteDocuments", {"collectionIds": ["users"]}
    )
    assert operation["response"] == {}
    assert await google.refused("GET", f"/v1/{DB_APP}/documents/users/a") == "NOT_FOUND"
    assert (await google.ok("GET", f"/v1/{DB_APP}/documents/pets/rex"))["name"].endswith("rex")


async def test_a_limited_key_sees_only_its_own_databases(
    google: Google, limited_google: Google
) -> None:
    await make_db(google)
    await make_db(google, "app-two")
    await make_db(google, "other-db")
    listed = await limited_google.ok("GET", f"/v1/{PROJECT}/databases")
    names = [db["name"] for db in listed["databases"]]
    assert DB_APP in names and f"{PROJECT}/databases/app-two" in names
    assert f"{PROJECT}/databases/other-db" not in names
    assert (
        await limited_google.refused(
            "POST", f"/v1/{PROJECT}/databases", {"locationId": "nam5"}, "databaseId=other-db"
        )
        == "PERMISSION_DENIED"
    )


async def test_index_create_get_list_delete(google: Google) -> None:
    op = await google.ok("POST", INDEXES, ASC_DESC)
    index = op["response"]
    assert index["state"] == "READY"
    assert index["name"].startswith(f"{GROUP}/indexes/")
    got = await google.ok("GET", f"/v1/{index['name']}")
    assert got["queryScope"] == "COLLECTION"
    listed = await google.ok("GET", INDEXES)
    assert [item["name"] for item in listed["indexes"]] == [index["name"]]
    assert await google.refused("POST", INDEXES, ASC_DESC) == "ALREADY_EXISTS"
    await google.ok("DELETE", f"/v1/{index['name']}")
    assert await google.refused("GET", f"/v1/{index['name']}") == "NOT_FOUND"


async def test_index_refusals(google: Google) -> None:
    bad_scope = {"queryScope": "NOPE", "fields": [{"fieldPath": "a", "order": "ASCENDING"}]}
    assert await google.refused("POST", INDEXES, bad_scope) == "INVALID_ARGUMENT"
    empty = {"queryScope": "COLLECTION", "fields": []}
    assert await google.refused("POST", INDEXES, empty) == "INVALID_ARGUMENT"
    both = {
        "queryScope": "COLLECTION",
        "fields": [{"fieldPath": "a", "order": "ASCENDING", "arrayConfig": "CONTAINS"}],
    }
    assert await google.refused("POST", INDEXES, both) == "INVALID_ARGUMENT"
    vector = {
        "queryScope": "COLLECTION",
        "fields": [{"fieldPath": "v", "vectorConfig": {"dimension": 3, "flat": {}}}],
    }
    assert await google.refused("POST", INDEXES, vector) == "UNIMPLEMENTED"
    assert await google.refused("GET", INDEXES, None, "filter=state%3DREADY") == "UNIMPLEMENTED"
    assert await google.refused("GET", f"{INDEXES}/missing") == "NOT_FOUND"


async def test_indexes_list_in_pages(google: Google) -> None:
    for field in ("a", "b", "c"):
        body = {
            "queryScope": "COLLECTION_GROUP",
            "fields": [{"fieldPath": field, "order": "ASCENDING"}],
        }
        await google.ok("POST", INDEXES, body)
    first = await google.ok("GET", INDEXES, None, "pageSize=2")
    assert len(first["indexes"]) == 2
    assert first["nextPageToken"]


async def test_field_settings_ttl_and_indexing(google: Google) -> None:
    name = f"{GROUP}/fields/expires"
    plain = await google.ok("GET", f"/v1/{name}")
    assert plain["name"] == name and "ttlConfig" not in plain
    await google.ok("PATCH", f"/v1/{name}", {"ttlConfig": {}}, "updateMask=ttlConfig")
    set_up = await google.ok("GET", f"/v1/{name}")
    assert set_up["ttlConfig"]["state"] == "ACTIVE"
    listed = await google.ok("GET", FIELDS)
    assert [f["name"] for f in listed["fields"]] == [name]
    await google.ok(
        "PATCH",
        f"/v1/{name}",
        {"indexConfig": {"indexes": [ASC_DESC]}},
        "updateMask=indexConfig",
    )
    assert (await google.ok("GET", f"/v1/{name}"))["indexConfig"]["indexes"]
    await google.ok("PATCH", f"/v1/{name}", {}, "updateMask=ttlConfig")
    assert "ttlConfig" not in await google.ok("GET", f"/v1/{name}")


async def test_field_refusals(google: Google) -> None:
    name = f"{GROUP}/fields/x"
    assert (
        await google.refused("PATCH", f"/v1/{name}", {"ttlConfig": {}}, "updateMask=name")
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused(
            "PATCH",
            f"/v1/{name}",
            {"ttlConfig": {"expirationOffset": "60s"}},
            "updateMask=ttlConfig",
        )
        == "UNIMPLEMENTED"
    )
    assert (
        await google.refused(
            "PATCH",
            f"/v1/{name}",
            {"indexConfig": {"indexes": [{"queryScope": "COLLECTION"}]}},
            "updateMask=indexConfig",
        )
        == "INVALID_ARGUMENT"
    )
    assert await google.refused("GET", f"/v1/{GROUP}/fields/x/extra") == "NOT_FOUND"


async def test_ttl_sweep_deletes_only_the_expired(google: Google, cloud: FastAPI) -> None:
    await google.ok(
        "PATCH", f"/v1/{GROUP}/fields/expires", {"ttlConfig": {}}, "updateMask=ttlConfig"
    )
    await google.ok(
        "POST",
        f"/v1/{DEFAULT}/documents/users",
        {"fields": {"expires": {"timestampValue": "2000-01-01T00:00:00Z"}}},
        "documentId=old",
    )
    await google.ok(
        "POST",
        f"/v1/{DEFAULT}/documents/users",
        {"fields": {"expires": {"timestampValue": "2999-01-01T00:00:00Z"}}},
        "documentId=new",
    )
    async with cloud.state.sessions.begin() as session:
        await fs_indexes.sweep(session, datetime.now(UTC))
    assert await google.refused("GET", f"/v1/{DEFAULT}/documents/users/old") == "NOT_FOUND"
    assert (await google.ok("GET", f"/v1/{DEFAULT}/documents/users/new"))["name"].endswith("new")


async def test_operations_are_listed_read_and_deleted(google: Google) -> None:
    await make_db(google)
    listed = await google.ok("GET", f"/v1/{PROJECT}/databases/app-one/operations")
    assert len(listed["operations"]) == 1
    name = listed["operations"][0]["name"]
    assert (await google.ok("GET", f"/v1/{name}"))["done"] is True
    assert await google.refused("POST", f"/v1/{name}:cancel", {}) == "FAILED_PRECONDITION"
    await google.ok("DELETE", f"/v1/{name}")
    assert await google.refused("GET", f"/v1/{name}") == "NOT_FOUND"


@pytest.mark.parametrize(
    "method, path",
    [
        ("POST", f"/v1/{PROJECT}/databases/app-one:exportDocuments"),
        ("POST", f"/v1/{PROJECT}/databases/app-one:importDocuments"),
        ("GET", f"/v1/{PROJECT}/databases/app-one/changeStreams"),
        ("GET", f"/v1/{PROJECT}/databases/app-one/userCreds"),
        ("GET", f"/v1/{PROJECT}/locations"),
    ],
)
async def test_refused_admin_calls_name_the_reason(google: Google, method: str, path: str) -> None:
    # The Host names Firestore: the locations are Secret Manager's too, without the name.
    response = await google.http.request(
        method,
        path,
        json={} if method == "POST" else None,
        headers={"authorization": f"Bearer {google.bearer}", "host": "firestore.localhost"},
    )
    assert response.status_code == 501
    assert response.json()["error"]["status"] == "UNIMPLEMENTED"
    assert response.json()["error"]["message"]
