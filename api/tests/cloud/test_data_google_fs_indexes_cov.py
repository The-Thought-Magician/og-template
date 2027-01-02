"""Firestore's composite indexes and field settings through the HTTP door, on Postgres: each rule
of an index body is refused with a 400 and nothing is stored, a field index may not be recursive,
an update needs a mask, and both lists go on from the page token they gave."""

from urllib.parse import urlencode

from app.cloud.data import google_fs_indexes as indexes

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_firestore_admin import FIELDS, GROUP, INDEXES

ASC = {"fieldPath": "a", "order": "ASCENDING"}


def index_body(**changes: object) -> dict:
    return {"queryScope": "COLLECTION", "fields": [ASC], **changes}


async def test_an_index_with_a_bad_field_count_density_or_scope_is_refused(
    google: Google,
) -> None:
    too_many = [
        {"fieldPath": f"f{i}", "order": "ASCENDING"} for i in range(indexes.MAX_INDEX_FIELDS + 1)
    ]
    bodies = [
        index_body(fields=too_many),
        index_body(density="DENSE_X"),
        index_body(apiScope="BOGUS"),
    ]
    for body in bodies:
        assert await google.refused("POST", INDEXES, body) == "INVALID_ARGUMENT"


async def test_an_index_field_with_a_bad_path_order_or_array_config_is_refused(
    google: Google,
) -> None:
    bodies = [
        index_body(fields=[{"fieldPath": "a*b", "order": "ASCENDING"}]),
        index_body(fields=[{"fieldPath": "a"}]),
        index_body(fields=[{"fieldPath": "a", "order": "SIDEWAYS"}]),
        index_body(fields=[{"fieldPath": "a", "arrayConfig": "BOGUS"}]),
    ]
    for body in bodies:
        assert await google.refused("POST", INDEXES, body) == "INVALID_ARGUMENT"
    assert (await google.ok("GET", INDEXES))["indexes"] == []


async def test_a_field_index_may_not_be_recursive(google: Google) -> None:
    name = f"{GROUP}/fields/scoped"
    recursive = {
        "indexConfig": {"indexes": [{"queryScope": "COLLECTION_RECURSIVE", "fields": [ASC]}]}
    }
    refused = await google.refused("PATCH", f"/v1/{name}", recursive, "updateMask=indexConfig")
    assert refused == "INVALID_ARGUMENT"
    assert "indexConfig" not in await google.ok("GET", f"/v1/{name}")


async def test_a_field_update_without_a_mask_is_refused(google: Google) -> None:
    name = f"{GROUP}/fields/masked"
    assert await google.refused("PATCH", f"/v1/{name}", {"ttlConfig": {}}) == "INVALID_ARGUMENT"


async def test_the_index_list_goes_on_from_its_page_token(google: Google) -> None:
    for field in ("a", "b", "c"):
        body = {
            "queryScope": "COLLECTION_GROUP",
            "fields": [{"fieldPath": field, "order": "ASCENDING"}],
        }
        await google.ok("POST", INDEXES, body)
    first = await google.ok("GET", INDEXES, None, "pageSize=2")
    query = urlencode({"pageSize": 2, "pageToken": first["nextPageToken"]})
    rest = await google.ok("GET", INDEXES, None, query)
    assert len(rest["indexes"]) == 1
    assert rest["nextPageToken"] == ""
    seen = [item["name"] for item in first["indexes"] + rest["indexes"]]
    assert len(set(seen)) == 3


async def test_the_field_list_goes_on_from_its_page_token(google: Google) -> None:
    for field in ("p", "q", "r"):
        await google.ok(
            "PATCH",
            f"/v1/{GROUP}/fields/{field}",
            {"ttlConfig": {}},
            "updateMask=ttlConfig",
        )
    first = await google.ok("GET", FIELDS, None, "pageSize=2")
    query = urlencode({"pageSize": 2, "pageToken": first["nextPageToken"]})
    rest = await google.ok("GET", FIELDS, None, query)
    assert [f["name"] for f in rest["fields"]] == [f"{GROUP}/fields/r"]
