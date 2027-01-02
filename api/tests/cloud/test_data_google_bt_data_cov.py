"""Bigtable's data calls through the HTTP door, for the checks the other tests do not reach: a
materialized view or an authorized view that is refused, a row range with an open start and a
closed end, a read or a sample over the scan limit, a sample spread over a table with more rows
than the sample count, a batch over the mutation limit, a row mutation with no mutations, and a
read-modify-write with no rules or a rule that is neither append nor increment."""

import base64

import pytest

from app.cloud.data import google_bt_data as data

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_bigtable import b64, instance, set_cell, table

INSTANCE = "projects/p/instances/instance-2"
TABLE = f"{INSTANCE}/tables/tb"
BASE = "/v2"


async def world(google: Google) -> None:
    await instance(google)
    await table(google)


async def write_rows(google: Google, count: int) -> None:
    """One cell in each of `count` rows, written in one batch: the row keys are r000, r001, ..."""
    entries = [
        {"rowKey": b64(f"r{index:03d}"), "mutations": [set_cell("cf", "c", "v", 1000)]}
        for index in range(count)
    ]
    answer = await google.ok("POST", f"{BASE}/{TABLE}:mutateRows", {"entries": entries})
    assert all(entry["status"]["code"] == 0 for entry in answer["entries"])


def keys(messages: list[dict]) -> list[str]:
    return [
        base64.b64decode(chunk["rowKey"]).decode()
        for message in messages
        for chunk in message.get("chunks", [])
    ]


async def test_a_materialized_view_is_not_built(google: Google) -> None:
    await world(google)
    body = {"tableName": TABLE, "materializedViewName": f"{TABLE}/views/v"}
    refused = await google.refused("POST", f"{BASE}/{TABLE}:readRows", body)
    assert refused == "UNIMPLEMENTED"


async def test_an_authorized_view_is_not_built_for_a_sample(google: Google) -> None:
    await world(google)
    refused = await google.refused(
        "GET", f"{BASE}/{TABLE}:sampleRowKeys", query="authorizedViewName=v"
    )
    assert refused == "UNIMPLEMENTED"


async def test_a_row_range_can_open_at_the_start_and_close_at_the_end(google: Google) -> None:
    await world(google)
    await write_rows(google, 4)
    rng = {"startKeyOpen": b64("r000"), "endKeyClosed": b64("r002")}
    messages = await google.ok("POST", f"{BASE}/{TABLE}:readRows", {"rows": {"rowRanges": [rng]}})
    assert keys(messages) == ["r001", "r002"]


async def test_a_read_over_the_scan_limit_is_refused(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    await world(google)
    await google.ok(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {
            "rowKey": b64("wide"),
            "mutations": [set_cell("cf", f"q{i:04d}", "v", 1000) for i in range(1001)],
        },
    )
    monkeypatch.setenv("GOOGLE_DATA_SCAN_LIMIT", "1000")
    refused = await google.refused("POST", f"{BASE}/{TABLE}:readRows", {"rows": {}})
    assert refused == "RESOURCE_EXHAUSTED"


async def test_a_sample_of_a_table_over_the_scan_limit_is_refused(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    await world(google)
    await write_rows(google, 1001)
    monkeypatch.setenv("GOOGLE_DATA_SCAN_LIMIT", "1000")
    refused = await google.refused("GET", f"{BASE}/{TABLE}:sampleRowKeys")
    assert refused == "RESOURCE_EXHAUSTED"


async def test_a_sample_spreads_at_most_the_sample_count_and_ends_at_the_last_row(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    await world(google)
    await write_rows(google, 5)
    monkeypatch.setattr(data, "MAX_SAMPLES", 2)
    samples = await google.ok("GET", f"{BASE}/{TABLE}:sampleRowKeys")
    assert [base64.b64decode(s["rowKey"]).decode() for s in samples] == ["r001", "r003", "r004"]
    offsets = [int(s["offsetBytes"]) for s in samples]
    assert offsets == sorted(offsets) and offsets[-1] == 5 * len(b"v")


async def test_a_batch_over_the_mutation_limit_is_refused(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    await world(google)
    monkeypatch.setattr(data, "MAX_MUTATIONS", 2)
    entries = [{"rowKey": b64(f"b{i}"), "mutations": []} for i in range(3)]
    refused = await google.refused("POST", f"{BASE}/{TABLE}:mutateRows", {"entries": entries})
    assert refused == "INVALID_ARGUMENT"


async def test_a_row_mutation_needs_at_least_one_mutation(google: Google) -> None:
    await world(google)
    refused = await google.refused(
        "POST", f"{BASE}/{TABLE}:mutateRow", {"rowKey": b64("r1"), "mutations": []}
    )
    assert refused == "INVALID_ARGUMENT"


async def test_a_read_modify_write_rule_is_append_or_increment(google: Google) -> None:
    await world(google)
    rule = {"familyName": "cf", "columnQualifier": b64("c"), "sumValue": 1}
    refused = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:readModifyWriteRow",
        {"rowKey": b64("r1"), "rules": [rule]},
    )
    assert refused == "INVALID_ARGUMENT"
