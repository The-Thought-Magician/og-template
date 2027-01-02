"""Firestore's pipelines through executePipeline, on Postgres: a stage's arguments are a list, a
source names a collection with a path that starts with a slash, a collection group names its ID, the
documents of a source are in the pipeline's database, an ordering names a direction, a removal names
fields by reference, and a scan over the limit is refused rather than cut short."""

from types import SimpleNamespace
from typing import Any

import pytest

from app.cloud.data import google_pipeline

from .data_google_support import DB, Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_pipeline import USERS, fn, order, seed

PIPELINE = f"/v1/{DB}/documents:executePipeline"
COLLECTION = {"name": "collection", "args": [{"referenceValue": "/users"}]}


def stage(name: str, *args: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "args": list(args)}


def ref(path: str) -> dict[str, Any]:
    return {"fieldReferenceValue": path}


async def run(google: Google, stages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    body = {"structuredPipeline": {"pipeline": {"stages": stages}}}
    answer = await google.ok("POST", PIPELINE, body)
    return answer[0]["results"]


async def refused(google: Google, stages: list[dict[str, Any]]) -> str:
    body = {"structuredPipeline": {"pipeline": {"stages": stages}}}
    return await google.refused("POST", PIPELINE, body)


async def test_a_stage_takes_a_list_of_arguments(google: Google) -> None:
    await seed(google)
    bad = stage("where")
    bad["args"] = "n"
    assert await refused(google, [COLLECTION, bad]) == "INVALID_ARGUMENT"


async def test_a_collection_source_path_starts_with_a_slash(google: Google) -> None:
    await seed(google)
    bare = stage("collection", {"referenceValue": "users"})
    assert await refused(google, [bare]) == "INVALID_ARGUMENT"


async def test_a_source_needs_a_reference_value(google: Google) -> None:
    await seed(google)
    text = stage("collection", {"stringValue": "users"})
    assert await refused(google, [text]) == "INVALID_ARGUMENT"


async def test_a_collection_group_names_its_collection_ID(google: Google) -> None:
    await seed(google)
    no_id = stage("collection_group", {"referenceValue": "/users"})
    assert await refused(google, [no_id]) == "INVALID_ARGUMENT"


async def test_documents_of_a_source_are_in_the_pipelines_database(google: Google) -> None:
    await seed(google)
    other = "projects/p/databases/app-other/documents/users/p1"
    assert await refused(google, [stage("documents", {"referenceValue": other})]) == (
        "INVALID_ARGUMENT"
    )


async def test_an_ordering_names_ascending_or_descending(google: Google) -> None:
    await seed(google)
    sideways = stage("sort", order("n", "sideways"))
    assert await refused(google, [COLLECTION, sideways]) == "INVALID_ARGUMENT"


async def test_a_removal_names_fields_by_reference_only(google: Google) -> None:
    await seed(google)
    by_value = stage("remove_fields", {"integerValue": "1"})
    assert await refused(google, [COLLECTION, by_value]) == "INVALID_ARGUMENT"


async def test_a_removal_of_a_path_the_document_lacks_changes_nothing(google: Google) -> None:
    await seed(google)
    through_number = stage("remove_fields", ref("n.inner"), ref("nope.x"))
    results = await run(google, [COLLECTION, through_number])
    names = sorted(row["name"].rsplit("/", 1)[1] for row in results if "name" in row)
    assert names == ["p1", "p2", "p3", "p4"]


async def test_a_scan_over_the_limit_is_refused_not_cut(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed(google)
    # The smallest limit the settings allow is 1000, so the limit is set on the pipeline's reader.
    monkeypatch.setattr(
        google_pipeline, "load_settings", lambda: SimpleNamespace(google_data_scan_limit=2)
    )
    everything = stage("database")
    assert await refused(google, [everything]) == "RESOURCE_EXHAUSTED"


async def test_a_removal_through_a_value_that_is_not_a_map_changes_nothing(google: Google) -> None:
    await seed(google)
    nested = stage("remove_fields", ref("nested.inner.x"))
    results = await run(google, [COLLECTION, nested])
    deep = [row for row in results if row["name"].endswith("/p4")][0]
    assert deep["fields"]["nested"]["mapValue"]["fields"]["inner"] == {"stringValue": "deep"}


async def test_an_aggregate_the_server_does_not_build_is_refused(google: Google) -> None:
    await seed(google)
    scalar = {"mapValue": {"fields": {"total": fn("abs", ref("n"))}}}
    assert await refused(google, [COLLECTION, stage("aggregate", scalar)]) == "UNIMPLEMENTED"


async def test_an_aggregate_must_be_a_function_of_the_fields(google: Google) -> None:
    await seed(google)
    plain = {"mapValue": {"fields": {"total": ref("n")}}}
    assert await refused(google, [COLLECTION, stage("aggregate", plain)]) == "INVALID_ARGUMENT"


async def test_an_aggregate_of_nothing_leaves_its_alias_out(google: Google) -> None:
    await seed(google)
    nothing = {"mapValue": {"fields": {"total": fn("sum", ref("nope"))}}}
    results = await run(google, [COLLECTION, stage("aggregate", nothing)])
    assert len(results) == 1
    assert "total" not in results[0].get("fields", {})


async def test_an_added_field_whose_value_is_absent_is_not_set(google: Google) -> None:
    await seed(google)
    added = {"mapValue": {"fields": {"ghost": ref("nope")}}}
    results = await run(google, [COLLECTION, stage("add_fields", added)])
    first = [row for row in results if row["name"].endswith("/p1")][0]
    assert "ghost" not in first["fields"]


async def test_a_document_whose_replacement_is_not_a_map_is_left_out(google: Google) -> None:
    await seed(google)
    results = await run(google, [COLLECTION, stage("replace_with", ref("n"))])
    assert results == []


async def test_a_distinct_field_whose_value_is_absent_is_not_set(google: Google) -> None:
    await seed(google)
    absent = {"mapValue": {"fields": {"ghost": ref("nope")}}}
    results = await run(google, [COLLECTION, stage("distinct", absent)])
    assert len(results) == 1
    assert "ghost" not in results[0].get("fields", {})


async def test_a_group_key_whose_value_is_absent_is_not_set(google: Google) -> None:
    await seed(google)
    total = {"mapValue": {"fields": {"total": fn("count")}}}
    by_ghost = {"mapValue": {"fields": {"ghost": ref("nope")}}}
    results = await run(google, [COLLECTION, stage("aggregate", total, by_ghost)])
    assert len(results) == 1
    assert "ghost" not in results[0].get("fields", {})


async def test_a_document_named_twice_in_a_write_pipeline_is_deleted_once(google: Google) -> None:
    await seed(google)
    named = {"referenceValue": f"{USERS}/p1"}
    stages = [
        stage("documents", named, named),
        stage("delete"),
    ]
    body = {
        "structuredPipeline": {"pipeline": {"stages": stages}},
        "newTransaction": {"readWrite": {}},
        "autoCommitTransaction": True,
    }
    await google.ok("POST", PIPELINE, body)
    assert await google.refused("GET", f"/v1/{USERS}/p1") == "NOT_FOUND"
