"""Bigtable's cells through the HTTP door, for the checks the other tests do not reach: GC rules by
age, intersection and union, the length of a row key and of the key as a whole, a SetCell into a
family the table lacks, a value over the size limit, a timestamp inside a millisecond,
DeleteFromFamily, a mutation of an unknown kind, and a read-modify-write that changes one column
twice."""

import base64

import pytest

from app.cloud.data import google_bt_cells as cells

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_bigtable import b64, set_cell

PROJECT = "projects/p"
INSTANCE = f"{PROJECT}/instances/instance-cells"
TABLE = f"{INSTANCE}/tables/tc"
BASE = "/v2"
SERVER_TIME = "-1"  # a timestampMicros of -1 is the server's time


async def make_instance(google: Google) -> None:
    await google.ok(
        "POST",
        f"{BASE}/{PROJECT}/instances",
        {
            "instanceId": "instance-cells",
            "instance": {"displayName": "cells"},
            "clusters": {"cluster-1": {"location": "us-central1-a", "serveNodes": 1}},
        },
    )


async def make_table(google: Google, families: dict, granularity: str = "MILLIS") -> None:
    await make_instance(google)
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/tables",
        {"tableId": "tc", "table": {"granularity": granularity, "columnFamilies": families}},
    )


async def write(google: Google, row: str, *mutations: dict) -> None:
    await google.ok(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {"rowKey": b64(row), "mutations": list(mutations)},
    )


async def read_cells(google: Google, row: str = "r1") -> list[tuple[str, str, str]]:
    """The (family, qualifier, value) of every cell the table shows in one row, in order."""
    messages = await google.ok(
        "POST", f"{BASE}/{TABLE}:readRows", {"rows": {"rowKeys": [b64(row)]}}
    )
    return [
        (
            chunk["familyName"],
            base64.b64decode(chunk["qualifier"]).decode(),
            base64.b64decode(chunk["value"]).decode(),
        )
        for message in messages
        for chunk in message.get("chunks", [])
    ]


async def test_a_max_age_rule_hides_cells_older_than_the_age(google: Google) -> None:
    await make_table(google, {"age": {"gcRule": {"maxAge": "3600s"}}})
    await write(
        google,
        "r1",
        set_cell("age", "c", "old", 1000),
        set_cell("age", "c", "new", int(SERVER_TIME)),
    )
    assert await read_cells(google) == [("age", "c", "new")]


async def test_an_intersection_drops_a_cell_that_one_rule_drops(google: Google) -> None:
    """One old cell: the newest version rule keeps it, the age rule drops it."""
    rule = {"intersection": {"rules": [{"maxNumVersions": 1}, {"maxAge": "3600s"}]}}
    await make_table(google, {"inter": {"gcRule": rule}})
    await write(google, "r1", set_cell("inter", "c", "old", 1000))
    assert await read_cells(google) == []


async def test_a_union_keeps_a_cell_that_one_rule_keeps(google: Google) -> None:
    """The same one old cell: the newest version rule keeps it, so the union keeps it."""
    rule = {"union": {"rules": [{"maxNumVersions": 1}, {"maxAge": "3600s"}]}}
    await make_table(google, {"union": {"gcRule": rule}})
    await write(google, "r1", set_cell("union", "c", "old", 1000))
    assert await read_cells(google) == [("union", "c", "old")]


async def test_a_gc_max_age_must_be_a_number_of_seconds(google: Google) -> None:
    await make_instance(google)
    body = {"tableId": "bad", "table": {"columnFamilies": {"cf": {"gcRule": {"maxAge": "abcs"}}}}}
    refused = await google.refused("POST", f"{BASE}/{INSTANCE}/tables", body)
    assert refused == "INVALID_ARGUMENT"


async def test_a_row_key_is_1_to_4096_bytes(google: Google) -> None:
    await make_table(google, {"cf": {}})
    empty = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {"rowKey": "", "mutations": [set_cell("cf", "c", "v", 1000)]},
    )
    assert empty == "INVALID_ARGUMENT"
    too_long = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {"rowKey": b64("k" * 4097), "mutations": [set_cell("cf", "c", "v", 1000)]},
    )
    assert too_long == "INVALID_ARGUMENT"


async def test_a_row_key_family_and_qualifier_together_are_at_most_2000_bytes(
    google: Google,
) -> None:
    await make_table(google, {"cf": {}})
    refused = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {"rowKey": b64("r1"), "mutations": [set_cell("cf", "q" * 2000, "v", 1000)]},
    )
    assert refused == "INVALID_ARGUMENT"


async def test_a_set_cell_into_a_family_the_table_lacks_is_refused(google: Google) -> None:
    await make_table(google, {"cf": {}})
    refused = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {"rowKey": b64("r1"), "mutations": [set_cell("nowhere", "c", "v", 1000)]},
    )
    assert refused == "INVALID_ARGUMENT"


async def test_a_value_over_the_size_limit_is_refused(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cells, "MAX_VALUE_BYTES", 4)
    await make_table(google, {"cf": {}})
    refused = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {"rowKey": b64("r1"), "mutations": [set_cell("cf", "c", "12345", 1000)]},
    )
    assert refused == "INVALID_ARGUMENT"
    await write(google, "r1", set_cell("cf", "c", "1234", 1000))
    assert await read_cells(google) == [("cf", "c", "1234")]


async def test_a_millis_table_refuses_a_timestamp_inside_a_millisecond(google: Google) -> None:
    await make_table(google, {"cf": {}})
    refused = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {"rowKey": b64("r1"), "mutations": [set_cell("cf", "c", "v", 1500)]},
    )
    assert refused == "INVALID_ARGUMENT"


async def test_delete_from_family_removes_only_that_family(google: Google) -> None:
    await make_table(google, {"a": {}, "b": {}})
    await write(google, "r1", set_cell("a", "c", "1", 1000), set_cell("b", "c", "2", 1000))
    delete = {"deleteFromFamily": {"familyName": "a"}}
    await google.ok(
        "POST", f"{BASE}/{TABLE}:mutateRow", {"rowKey": b64("r1"), "mutations": [delete]}
    )
    assert await read_cells(google) == [("b", "c", "2")]


async def test_a_mutation_of_an_unknown_kind_is_refused(google: Google) -> None:
    await make_table(google, {"cf": {}})
    refused = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {"rowKey": b64("r1"), "mutations": [{"unknownKind": {}}]},
    )
    assert refused == "INVALID_ARGUMENT"


async def test_read_modify_write_answers_both_changes_to_one_column(google: Google) -> None:
    await make_table(google, {"cf": {}}, granularity="MICROS")
    rules = [
        {"familyName": "cf", "columnQualifier": b64("c"), "appendValue": b64("ab")},
        {"familyName": "cf", "columnQualifier": b64("c"), "appendValue": b64("cd")},
    ]
    answer = await google.ok(
        "POST",
        f"{BASE}/{TABLE}:readModifyWriteRow",
        {"rowKey": b64("r1"), "rules": rules},
    )
    cells_shown = answer["row"]["families"][0]["columns"][0]["cells"]
    assert len(cells_shown) == 1, "one cell per timestamp, with its final value"
    assert base64.b64decode(cells_shown[0]["value"]) == b"abcd"


async def test_read_modify_write_with_no_rules_is_refused(google: Google) -> None:
    await make_table(google, {"cf": {}})
    refused = await google.refused(
        "POST", f"{BASE}/{TABLE}:readModifyWriteRow", {"rowKey": b64("r1"), "rules": []}
    )
    assert refused == "INVALID_ARGUMENT"


def test_a_column_with_two_versions_is_one_column_of_two_cells() -> None:
    """row_json groups the versions of one column under that column, newest first as given."""
    newer = cells.Cell("cf", b"c", 2000, b"new")
    older = cells.Cell("cf", b"c", 1000, b"old")
    row = cells.row_json(b"r1", [newer, older])
    columns = row["families"][0]["columns"]
    assert len(columns) == 1
    assert [c["timestampMicros"] for c in columns[0]["cells"]] == ["2000", "1000"]
