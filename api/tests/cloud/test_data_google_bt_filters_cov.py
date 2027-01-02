"""Bigtable's row filters through ReadRows, checked on one row of four cells: a:x at 1000 and 2000,
a:y at 1000 and b:x at 1000. Each filter keeps exactly the cells it should, including the ones the
other tests do not reach: a column range with an open start or end, a value range, a timestamp
range, the offset, limit and per-column limits, the transformers, the interleave and condition
filters, a sample, the sink filter that is not built, a nesting deeper than 20, a regular
expression over a value longer than 4,096 characters, and a pattern that is not text."""

import base64
from typing import Any

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_bigtable import b64, set_cell

PROJECT = "projects/p"
INSTANCE = f"{PROJECT}/instances/instance-f"
TABLE = f"{INSTANCE}/tables/tf"
BASE = "/v2"


async def make_world(google: Google) -> None:
    await google.ok(
        "POST",
        f"{BASE}/{PROJECT}/instances",
        {
            "instanceId": "instance-f",
            "instance": {"displayName": "filters"},
            "clusters": {"cluster-1": {"location": "us-central1-a", "serveNodes": 1}},
        },
    )
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/tables",
        {
            "tableId": "tf",
            "table": {
                "granularity": "MILLIS",
                "columnFamilies": {"a": {}, "b": {}},
            },
        },
    )
    await google.ok(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {
            "rowKey": b64("r1"),
            "mutations": [
                set_cell("a", "x", "v1", 1000),
                set_cell("a", "x", "v2", 2000),
                set_cell("a", "y", "w1", 1000),
                set_cell("b", "x", "u1", 1000),
            ],
        },
    )


async def filtered(google: Google, flt: dict[str, Any]) -> list[tuple[str, str, int, str]]:
    """The (family, qualifier, timestamp, value) of the cells a row filter keeps, in order."""
    messages = await google.ok(
        "POST",
        f"{BASE}/{TABLE}:readRows",
        {"rows": {"rowKeys": [b64("r1")]}, "filter": flt},
    )
    return [
        (
            chunk["familyName"],
            base64.b64decode(chunk["qualifier"]).decode(),
            int(chunk["timestampMicros"]),
            base64.b64decode(chunk.get("value", "")).decode(),
        )
        for message in messages
        for chunk in message.get("chunks", [])
    ]


ALL = [
    ("a", "x", 2000, "v2"),
    ("a", "x", 1000, "v1"),
    ("a", "y", 1000, "w1"),
    ("b", "x", 1000, "u1"),
]


async def test_a_pass_all_and_a_block_all_filter(google: Google) -> None:
    await make_world(google)
    assert await filtered(google, {"passAllFilter": True}) == ALL
    assert await filtered(google, {"blockAllFilter": True}) == []


async def test_a_row_key_regex_keeps_the_row_or_drops_it(google: Google) -> None:
    await make_world(google)
    assert await filtered(google, {"rowKeyRegexFilter": b64("r.*")}) == ALL
    assert await filtered(google, {"rowKeyRegexFilter": b64("s.*")}) == []


async def test_a_family_regex_keeps_the_families_it_matches(google: Google) -> None:
    await make_world(google)
    kept = await filtered(google, {"familyNameRegexFilter": "a"})
    assert kept == [cell for cell in ALL if cell[0] == "a"]


async def test_a_qualifier_regex_keeps_the_qualifiers_it_matches(google: Google) -> None:
    await make_world(google)
    kept = await filtered(google, {"columnQualifierRegexFilter": b64("x")})
    assert kept == [cell for cell in ALL if cell[1] == "x"]


async def test_a_column_range_with_an_open_start_skips_the_start(google: Google) -> None:
    await make_world(google)
    rng = {"familyName": "a", "startQualifierOpen": b64("x")}
    assert await filtered(google, {"columnRangeFilter": rng}) == [("a", "y", 1000, "w1")]


async def test_a_column_range_with_a_closed_end_keeps_the_end(google: Google) -> None:
    await make_world(google)
    rng = {"familyName": "a", "endQualifierClosed": b64("x")}
    kept = await filtered(google, {"columnRangeFilter": rng})
    assert kept == [("a", "x", 2000, "v2"), ("a", "x", 1000, "v1")]


async def test_a_column_range_with_a_closed_start_drops_what_comes_before(google: Google) -> None:
    await make_world(google)
    rng = {"familyName": "a", "startQualifierClosed": b64("y")}
    assert await filtered(google, {"columnRangeFilter": rng}) == [("a", "y", 1000, "w1")]


async def test_a_column_range_with_an_open_end_drops_the_end(google: Google) -> None:
    await make_world(google)
    rng = {"familyName": "a", "endQualifierOpen": b64("y")}
    kept = await filtered(google, {"columnRangeFilter": rng})
    assert kept == [("a", "x", 2000, "v2"), ("a", "x", 1000, "v1")]


async def test_a_value_range_keeps_the_values_inside_it(google: Google) -> None:
    await make_world(google)
    rng = {"startValueClosed": b64("v1"), "endValueOpen": b64("v3")}
    kept = await filtered(google, {"valueRangeFilter": rng})
    assert kept == [("a", "x", 2000, "v2"), ("a", "x", 1000, "v1")]


async def test_a_timestamp_range_is_half_open(google: Google) -> None:
    await make_world(google)
    late = await filtered(google, {"timestampRangeFilter": {"startTimestampMicros": "2000"}})
    assert late == [("a", "x", 2000, "v2")]
    early = await filtered(google, {"timestampRangeFilter": {"endTimestampMicros": "2000"}})
    assert early == [cell for cell in ALL if cell[2] == 1000]


async def test_a_cells_per_row_offset_and_limit(google: Google) -> None:
    await make_world(google)
    assert await filtered(google, {"cellsPerRowLimitFilter": 2}) == ALL[:2]
    assert await filtered(google, {"cellsPerRowOffsetFilter": 2}) == ALL[2:]


async def test_a_cells_per_column_limit_keeps_the_newest_of_each_column(google: Google) -> None:
    await make_world(google)
    kept = await filtered(google, {"cellsPerColumnLimitFilter": 1})
    assert kept == [("a", "x", 2000, "v2"), ("a", "y", 1000, "w1"), ("b", "x", 1000, "u1")]


async def test_a_strip_value_transformer_empties_the_values(google: Google) -> None:
    await make_world(google)
    kept = await filtered(google, {"stripValueTransformer": True})
    assert kept == [(f, q, ts, "") for f, q, ts, _ in ALL]


async def test_an_apply_label_transformer_adds_its_label(google: Google) -> None:
    await make_world(google)
    messages = await google.ok(
        "POST",
        f"{BASE}/{TABLE}:readRows",
        {
            "rows": {"rowKeys": [b64("r1")]},
            "filter": {"applyLabelTransformer": "lbl"},
        },
    )
    labels = [label for m in messages for c in m.get("chunks", []) for label in c["labels"]]
    assert labels == ["lbl"] * 4


async def test_an_interleave_merges_its_parts_without_repeats(google: Google) -> None:
    await make_world(google)
    parts = [{"cellsPerRowLimitFilter": 1}, {"cellsPerRowOffsetFilter": 3}]
    assert await filtered(google, {"interleave": {"filters": parts}}) == [
        ("a", "x", 2000, "v2"),
        ("b", "x", 1000, "u1"),
    ]


async def test_a_condition_takes_the_true_or_the_false_branch(google: Google) -> None:
    await make_world(google)
    predicate = {"valueRegexFilter": b64("v1")}
    true_branch = {
        "condition": {"predicateFilter": predicate, "trueFilter": {"passAllFilter": True}}
    }
    assert await filtered(google, true_branch) == ALL
    false_branch = {
        "condition": {
            "predicateFilter": {"valueRegexFilter": b64("zz")},
            "trueFilter": {"passAllFilter": True},
            "falseFilter": {"blockAllFilter": True},
        }
    }
    assert await filtered(google, false_branch) == []


async def test_a_condition_with_no_branch_for_its_answer_keeps_nothing(google: Google) -> None:
    await make_world(google)
    no_false = {
        "condition": {
            "predicateFilter": {"valueRegexFilter": b64("zz")},
            "trueFilter": {"passAllFilter": True},
        }
    }
    assert await filtered(google, no_false) == []


async def test_a_condition_needs_a_predicate(google: Google) -> None:
    await make_world(google)
    refused = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:readRows",
        {"rows": {"rowKeys": [b64("r1")]}, "filter": {"condition": {"trueFilter": {}}}},
    )
    assert refused == "INVALID_ARGUMENT"


async def test_a_row_sample_keeps_the_row_or_drops_it_whole(google: Google) -> None:
    await make_world(google)
    kept = await filtered(google, {"rowSampleFilter": 0.5})
    assert kept in (ALL, [])


async def test_a_row_sample_probability_is_between_0_and_1(google: Google) -> None:
    await make_world(google)
    refused = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:readRows",
        {"rows": {"rowKeys": [b64("r1")]}, "filter": {"rowSampleFilter": 1.5}},
    )
    assert refused == "INVALID_ARGUMENT"


async def test_a_sink_filter_is_not_built(google: Google) -> None:
    await make_world(google)
    refused = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:readRows",
        {"rows": {"rowKeys": [b64("r1")]}, "filter": {"sink": {}}},
    )
    assert refused == "UNIMPLEMENTED"


async def test_a_filter_nested_deeper_than_20_is_refused(google: Google) -> None:
    await make_world(google)
    flt: dict[str, Any] = {"passAllFilter": True}
    for _ in range(21):
        flt = {"chain": {"filters": [flt]}}
    refused = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:readRows",
        {"rows": {"rowKeys": [b64("r1")]}, "filter": flt},
    )
    assert refused == "INVALID_ARGUMENT"


async def test_a_regex_filter_after_every_cell_is_gone_reads_nothing(google: Google) -> None:
    await make_world(google)
    flt = {"chain": {"filters": [{"blockAllFilter": True}, {"valueRegexFilter": b64("v.*")}]}}
    assert await filtered(google, flt) == []


async def test_a_regex_pattern_must_be_text(google: Google) -> None:
    await make_world(google)
    refused = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:readRows",
        {"rows": {"rowKeys": [b64("r1")]}, "filter": {"familyNameRegexFilter": 5}},
    )
    assert refused == "INVALID_ARGUMENT"


async def test_a_regex_over_a_value_longer_than_the_subject_limit_is_refused(
    google: Google,
) -> None:
    await make_world(google)
    await google.ok(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {
            "rowKey": b64("big"),
            "mutations": [set_cell("a", "x", "z" * 4097, 1000)],
        },
    )
    refused = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:readRows",
        {
            "rows": {"rowKeys": [b64("big")]},
            "filter": {"valueRegexFilter": b64("z.*")},
        },
    )
    assert refused == "INVALID_ARGUMENT"
