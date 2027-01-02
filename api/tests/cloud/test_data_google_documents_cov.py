"""Firestore's document reads and writes through the HTTP door, on Postgres: a masked read keeps
only the nested paths it names, a masked write removes the nested paths the body lacks, an update
time precondition must match, a transform of a missing document and an empty write are refused,
a batch read can open a transaction, and a page token must name a document of this database."""

import base64
from urllib.parse import quote

from .data_google_support import DB, DOCS, Google, google, google_on, limited_google  # noqa: F401

USERS = f"{DOCS}/users"


def num(value: int) -> dict:
    return {"integerValue": str(value)}


async def make_nested(google: Google) -> None:
    fields = {
        "a": {"mapValue": {"fields": {"b": num(1), "c": num(2)}}},
        "z": num(3),
    }
    await google.ok("POST", f"/v1/{USERS}", {"fields": fields}, "documentId=m1")


async def test_a_masked_read_keeps_only_the_nested_paths_it_names(google: Google) -> None:
    await make_nested(google)
    query = "mask.fieldPaths=a.b&mask.fieldPaths=q.r"
    got = await google.ok("GET", f"/v1/{USERS}/m1", None, query)
    assert got["fields"] == {"a": {"mapValue": {"fields": {"b": num(1)}}}}


async def test_a_masked_write_removes_the_nested_paths_the_body_lacks(google: Google) -> None:
    await make_nested(google)
    query = "updateMask.fieldPaths=a.b&updateMask.fieldPaths=q.r"
    await google.ok("PATCH", f"/v1/{USERS}/m1", {"fields": {}}, query)
    got = await google.ok("GET", f"/v1/{USERS}/m1")
    assert got["fields"] == {"a": {"mapValue": {"fields": {"c": num(2)}}}, "z": num(3)}


async def test_an_update_time_precondition_must_match_the_document(google: Google) -> None:
    await make_nested(google)
    current = (await google.ok("GET", f"/v1/{USERS}/m1"))["updateTime"]
    stale = "2000-01-01T00:00:00Z"
    body = {"fields": {"z": num(4)}}
    refused = await google.refused(
        "PATCH", f"/v1/{USERS}/m1", body, f"currentDocument.updateTime={quote(stale)}"
    )
    assert refused == "FAILED_PRECONDITION"
    await google.ok(
        "PATCH", f"/v1/{USERS}/m1", body, f"currentDocument.updateTime={quote(current)}"
    )
    assert (await google.ok("GET", f"/v1/{USERS}/m1"))["fields"]["z"] == num(4)


async def test_a_transform_of_a_missing_document_is_not_found(google: Google) -> None:
    transform = {
        "transform": {
            "document": f"{USERS}/nobody",
            "fieldTransforms": [{"fieldPath": "n", "increment": num(1)}],
        }
    }
    body = {"writes": [transform]}
    assert await google.refused("POST", f"/v1/{DB}/documents:commit", body) == "NOT_FOUND"


async def test_a_write_that_is_not_an_update_a_delete_or_a_transform_is_refused(
    google: Google,
) -> None:
    assert await google.refused("POST", f"/v1/{DB}/documents:commit", {"writes": [{}]}) == (
        "INVALID_ARGUMENT"
    )


async def test_a_batch_read_in_a_new_read_write_transaction_answers_with_its_token(
    google: Google,
) -> None:
    await make_nested(google)
    body = {"documents": [], "newTransaction": {"readWrite": {}}}
    answers = await google.ok("POST", f"/v1/{DB}/documents:batchGet", body)
    assert len(answers) == 1 and answers[0]["transaction"]
    token = answers[0]["transaction"]
    again = {"documents": [f"{USERS}/m1"], "transaction": token}
    found = await google.ok("POST", f"/v1/{DB}/documents:batchGet", again)
    assert found[0]["found"]["name"] == f"{USERS}/m1"
    assert found[0]["transaction"] == token


async def test_a_batch_read_names_documents_of_one_database(google: Google) -> None:
    other = "projects/p/databases/app-other/documents/users/a"
    body = {"documents": [f"{USERS}/m1", other]}
    assert await google.refused("POST", f"/v1/{DB}/documents:batchGet", body) == (
        "INVALID_ARGUMENT"
    )


async def test_a_rollback_names_the_transaction_to_end(google: Google) -> None:
    assert await google.refused("POST", f"/v1/{DB}/documents:rollback", {}) == "INVALID_ARGUMENT"


async def test_a_page_token_must_name_a_document_of_this_database(google: Google) -> None:
    not_text = base64.urlsafe_b64encode(b"\xff\xfe").decode()
    elsewhere = base64.urlsafe_b64encode(b"projects/other/databases/x").decode()
    for token in (not_text, elsewhere):
        query = f"pageToken={quote(token)}"
        assert await google.refused("GET", f"/v1/{USERS}", None, query) == "INVALID_ARGUMENT"


async def test_a_commit_precondition_on_update_time_and_a_delete_of_nothing(google: Google) -> None:
    await make_nested(google)
    current = (await google.ok("GET", f"/v1/{USERS}/m1"))["updateTime"]
    patch = {"update": {"name": f"{USERS}/m1", "fields": {"z": num(5)}}}
    stale = {"currentDocument": {"updateTime": "2000-01-01T00:00:00Z"}}
    refused = await google.refused(
        "POST", f"/v1/{DB}/documents:commit", {"writes": [patch | stale]}
    )
    assert refused == "FAILED_PRECONDITION"
    right = {"currentDocument": {"updateTime": current}}
    await google.ok("POST", f"/v1/{DB}/documents:commit", {"writes": [patch | right]})
    assert (await google.ok("GET", f"/v1/{USERS}/m1"))["fields"]["z"] == num(5)
    gone = {"delete": f"{USERS}/nobody"}
    await google.ok("POST", f"/v1/{DB}/documents:commit", {"writes": [gone]})


async def test_a_commit_in_a_transaction_ends_it(google: Google) -> None:
    await make_nested(google)
    begun = await google.ok("POST", f"/v1/{DB}/documents:beginTransaction", {})
    write = {"update": {"name": f"{USERS}/m1", "fields": {"z": num(6)}}}
    body = {"writes": [write], "transaction": begun["transaction"]}
    await google.ok("POST", f"/v1/{DB}/documents:commit", body)
    assert (await google.ok("GET", f"/v1/{USERS}/m1"))["fields"]["z"] == num(6)


async def test_a_batch_read_in_a_read_only_transaction_answers_with_its_token(
    google: Google,
) -> None:
    await make_nested(google)
    body = {"documents": [f"{USERS}/m1"], "newTransaction": {"readOnly": {}}}
    answers = await google.ok("POST", f"/v1/{DB}/documents:batchGet", body)
    assert answers[0]["found"]["name"] == f"{USERS}/m1"
    assert answers[0]["transaction"]


async def test_a_document_path_with_nothing_after_its_parent_is_refused(google: Google) -> None:
    await make_nested(google)
    body = {"fields": {}}
    assert await google.refused("POST", f"/v1/{USERS}/m1/", body, "documentId=x") == (
        "INVALID_ARGUMENT"
    )


async def test_a_commit_that_says_exists_is_kept_when_the_document_is_as_said(
    google: Google,
) -> None:
    await make_nested(google)
    there = {"update": {"name": f"{USERS}/m1", "fields": {"z": num(7)}}}
    await google.ok(
        "POST",
        f"/v1/{DB}/documents:commit",
        {"writes": [there | {"currentDocument": {"exists": True}}]},
    )
    new = {"update": {"name": f"{USERS}/fresh", "fields": {"z": num(8)}}}
    await google.ok(
        "POST",
        f"/v1/{DB}/documents:commit",
        {"writes": [new | {"currentDocument": {"exists": False}}]},
    )
    assert (await google.ok("GET", f"/v1/{USERS}/fresh"))["fields"]["z"] == num(8)
