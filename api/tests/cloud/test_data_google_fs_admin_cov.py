"""Firestore's database settings and operations through the HTTP door, on Postgres: the delete
protection and concurrency a database is made with are checked, a missing database cannot be
patched or deleted, a bulk delete with namespaces is refused, the settings can be changed through
a query-string update mask, and the operation list goes on from its page token."""

from urllib.parse import urlencode

from .data_google_support import DB, DOCS, Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_firestore_admin import PROJECT, make_db


async def test_a_database_can_be_protected_through_a_query_update_mask(google: Google) -> None:
    await make_db(google)
    path = f"/v1/{PROJECT}/databases/app-one"
    body = {"deleteProtectionState": "DELETE_PROTECTION_ENABLED"}
    await google.ok("PATCH", path, body, "updateMask.fieldPaths=deleteProtectionState")
    got = await google.ok("GET", path)
    assert got["deleteProtectionState"] == "DELETE_PROTECTION_ENABLED"


async def test_a_database_with_an_unknown_delete_protection_or_concurrency_is_refused(
    google: Google,
) -> None:
    await make_db(google)
    path = f"/v1/{PROJECT}/databases/app-one"
    unknown = {"deleteProtectionState": "MAYBE"}
    assert await google.refused("PATCH", path, unknown, "updateMask=deleteProtectionState") == (
        "INVALID_ARGUMENT"
    )
    body = {"locationId": "nam5", "concurrencyMode": "SOMETIMES"}
    created = await google.refused("POST", f"/v1/{PROJECT}/databases", body, "databaseId=app-two")
    assert created == "INVALID_ARGUMENT"


async def test_an_app_engine_mode_given_at_creation_is_kept(google: Google) -> None:
    body = {"locationId": "nam5", "type": "FIRESTORE_NATIVE", "appEngineIntegrationMode": "ENABLED"}
    await google.ok("POST", f"/v1/{PROJECT}/databases", body, "databaseId=app-ae")
    got = await google.ok("GET", f"/v1/{PROJECT}/databases/app-ae")
    assert got["appEngineIntegrationMode"] == "ENABLED"


async def test_a_missing_database_cannot_be_patched_or_deleted(google: Google) -> None:
    missing = f"/v1/{PROJECT}/databases/app-missing"
    patch = {"deleteProtectionState": "DELETE_PROTECTION_DISABLED"}
    patched = await google.refused("PATCH", missing, patch, "updateMask=deleteProtectionState")
    assert patched == "NOT_FOUND"
    assert await google.refused("DELETE", missing) == "NOT_FOUND"


async def test_a_bulk_delete_with_namespaces_is_refused(google: Google) -> None:
    await make_db(google)
    body = {"namespaceIds": ["team"]}
    assert (
        await google.refused("POST", f"/v1/{PROJECT}/databases/app-one:bulkDeleteDocuments", body)
        == "UNIMPLEMENTED"
    )


async def test_the_operation_list_goes_on_from_its_page_token(google: Google) -> None:
    await make_db(google)
    await google.ok(
        "PATCH",
        f"/v1/{PROJECT}/databases/app-one",
        {"deleteProtectionState": "DELETE_PROTECTION_DISABLED"},
        "updateMask=deleteProtectionState",
    )
    path = f"/v1/{PROJECT}/databases/app-one/operations"
    first = await google.ok("GET", path, None, "pageSize=1")
    query = urlencode({"pageSize": 1, "pageToken": first["nextPageToken"]})
    rest = await google.ok("GET", path, None, query)
    assert len(first["operations"]) == 1 and len(rest["operations"]) == 1
    assert rest["operations"][0]["name"] != first["operations"][0]["name"]
    assert rest["nextPageToken"] == ""


async def test_a_bulk_delete_without_collections_deletes_every_document(google: Google) -> None:
    await google.ok("POST", f"/v1/{DOCS}/users", {"fields": {}}, "documentId=a")
    await google.ok("POST", f"/v1/{DOCS}/pets", {"fields": {}}, "documentId=b")
    await google.ok("POST", f"/v1/{DB}:bulkDeleteDocuments", {})
    assert await google.refused("GET", f"/v1/{DOCS}/users/a") == "NOT_FOUND"
    assert await google.refused("GET", f"/v1/{DOCS}/pets/b") == "NOT_FOUND"


async def test_the_default_database_is_deleted_as_an_empty_one_and_stays(google: Google) -> None:
    await google.ok("DELETE", f"/v1/{DB}")
    assert (await google.ok("GET", f"/v1/{DB}"))["name"] == f"{DB}"
