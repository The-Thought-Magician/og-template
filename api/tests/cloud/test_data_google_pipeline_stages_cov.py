"""Firestore pipeline stages that the other pipeline tests do not reach: a subcollection reads the
documents under each stored document and nothing under a literal; an update writes only the fields
whose expression has a value; an unnest gives one document per array element with its position;
a let takes a map; a delete plans only the documents that are stored; and a nearest stage writes
its distance. The pure ones run without a database; the others go through the HTTP door."""

from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.data import google_pipeline_stages as stages
from app.cloud.data.google_pipeline_base import Env

from .data_google_support import DB, Google, google, google_on  # noqa: F401
from .test_data_google_pipeline import USERS, seed

PIPELINE = f"/v1/{DB}/documents:executePipeline"


def num(value: int) -> dict[str, Any]:
    return {"integerValue": str(value)}


def text(value: str) -> dict[str, Any]:
    return {"stringValue": value}


def ref(path: str) -> dict[str, Any]:
    return {"fieldReferenceValue": path}


def arr(*values: dict[str, Any]) -> dict[str, Any]:
    return {"arrayValue": {"values": list(values)}}


def mapped(**fields: dict[str, Any]) -> dict[str, Any]:
    return {"mapValue": {"fields": fields}}


def stage(name: str, *args: dict[str, Any], **options: Any) -> dict[str, Any]:
    return {"name": name, "args": list(args), "options": options}


async def write_run(google: Google, pipeline_stages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A pipeline that writes: it runs in a read-write transaction and commits at the end."""
    body = {
        "structuredPipeline": {"pipeline": {"stages": pipeline_stages}},
        "newTransaction": {"readWrite": {}},
        "autoCommitTransaction": True,
    }
    answer = await google.ok("POST", PIPELINE, body)
    return answer[0].get("results", [])


def names(results: list[dict[str, Any]]) -> list[str]:
    return sorted(row["name"].rsplit("/", 1)[1] for row in results if "name" in row)


async def test_a_subcollection_reads_the_documents_under_each_stored_document(
    google: Google,
) -> None:
    await seed(google)
    await google.ok("POST", f"/v1/{USERS}/p1/orders?documentId=o1", {"fields": {}})
    body = {
        "structuredPipeline": {
            "pipeline": {
                "stages": [
                    {"name": "collection", "args": [{"referenceValue": "/users"}]},
                    stage("subcollection", text("orders")),
                ]
            }
        }
    }
    answer = await google.ok("POST", PIPELINE, body)
    assert names(answer[0]["results"]) == ["o1"]


async def test_a_subcollection_of_literal_documents_finds_nothing(google: Google) -> None:
    await seed(google)
    body = {
        "structuredPipeline": {
            "pipeline": {
                "stages": [
                    stage("literals", mapped(a=num(1))),
                    stage("subcollection", text("orders")),
                ]
            }
        }
    }
    answer = await google.ok("POST", PIPELINE, body)
    assert names(answer[0].get("results", [])) == []


async def test_an_update_writes_the_fields_whose_expression_has_a_value(google: Google) -> None:
    await seed(google)
    update = stage("update", mapped(kind=text("z"), gone=ref("missing")))
    named = {"referenceValue": f"{USERS}/p1"}
    await write_run(google, [stage("documents", named), update])
    got = await google.ok("GET", f"/v1/{USERS}/p1")
    assert got["fields"]["kind"] == text("z")
    assert "gone" not in got["fields"]


async def test_an_unnest_gives_a_document_per_element_with_its_position(google: Google) -> None:
    await seed(google)
    await google.ok(
        "POST",
        f"/v1/{USERS}?documentId=q1",
        {"fields": {"tags": arr(text("a"), text("b"))}},
    )
    unnest = stage("unnest", ref("tags"), ref("tag"), index_field=ref("i"))
    body = {
        "structuredPipeline": {
            "pipeline": {
                "stages": [
                    {"name": "collection", "args": [{"referenceValue": "/users"}]},
                    unnest,
                ]
            }
        }
    }
    answer = await google.ok("POST", PIPELINE, body)
    pairs = sorted(
        (row["fields"]["tag"]["stringValue"], row["fields"]["i"]["integerValue"])
        for row in answer[0]["results"]
    )
    assert pairs == [("a", "0"), ("b", "1"), ("x", "0")]


async def test_a_delete_removes_the_stored_documents_it_is_given(google: Google) -> None:
    await seed(google)
    named = {"referenceValue": f"{USERS}/p2"}
    await write_run(google, [stage("documents", named), stage("delete")])
    assert await google.refused("GET", f"/v1/{USERS}/p2") == "NOT_FOUND"
    assert (await google.ok("GET", f"/v1/{USERS}/p3"))["name"].endswith("/p3")


def test_a_let_takes_a_map_of_names_and_refuses_anything_else() -> None:
    items = [stages.Item(None, {}, None, Env())]
    with pytest.raises(Refused) as caught:
        stages.let(items, [text("x")])
    assert caught.value.code == "INVALID_ARGUMENT"


def test_a_delete_plans_nothing_for_a_literal_document() -> None:
    plans: list[stages.Plan] = []
    items = [stages.Item(None, {"a": num(1)}, None)]
    assert stages.plan_delete(items, plans) == items
    assert plans == []


def test_an_unnest_drops_a_document_whose_field_is_not_an_array() -> None:
    items = [stages.Item(None, {"a": num(1)}, None)]
    assert stages.unnest(items, [ref("a"), ref("b")], {}) == []


def test_an_unnest_without_an_index_field_gives_no_position() -> None:
    items = [stages.Item(None, {"a": arr(num(7))}, None)]
    out = stages.unnest(items, [ref("a"), ref("b")], {})
    assert [item.fields["b"] for item in out] == [num(7)]
    assert "i" not in out[0].fields


def test_a_nearest_stage_writes_its_distance_and_keeps_the_nearest_first() -> None:
    items = [
        stages.Item(None, {"v": arr(num(3), num(4))}, None),
        stages.Item(None, {"v": arr(num(0), num(0))}, None),
    ]
    out = stages.find_nearest(
        items,
        [ref("v"), arr(num(0), num(0)), text("euclidean")],
        {"distance_field": ref("d")},
    )
    assert [item.fields["d"] for item in out] == [{"doubleValue": 0.0}, {"doubleValue": 5.0}]
