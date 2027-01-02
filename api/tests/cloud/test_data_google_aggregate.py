"""Bigtable's aggregate column families through the HTTP door on Postgres: Sum, Max and Min over
Int64
cells, AddToCell and MergeToCell, and every refusal of them (a raw family, a SetCell into an
aggregate,
a wrong input, a HyperLogLog++ or ordered-code family, and a key outside its prefix)."""

import base64

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401

PROJECT = "projects/p"
INSTANCE = f"{PROJECT}/instances/instance-1"
TABLE = f"{INSTANCE}/tables/agg"
BASE = "/v2"


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def aggregate(kind: str, encoding: str = "bigEndianBytes") -> dict:
    return {"aggregateType": {"inputType": {"int64Type": {"encoding": {encoding: {}}}}, kind: {}}}


async def make_world(google: Google) -> None:
    await google.ok(
        "POST",
        f"{BASE}/{PROJECT}/instances",
        {
            "instanceId": "instance-1",
            "instance": {"displayName": "instance-1"},
            "clusters": {"cluster-1": {"location": "us-central1-a", "serveNodes": 1}},
        },
        "",
    )
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/tables",
        {
            "tableId": "agg",
            "table": {
                "columnFamilies": {
                    "sum": {"valueType": aggregate("sum")},
                    "mx": {"valueType": aggregate("max")},
                    "mn": {"valueType": aggregate("min")},
                    "raw": {},
                }
            },
        },
    )


def add(family: str, number: int, qualifier: str = "c", ts: str = "0") -> dict:
    return {
        "addToCell": {
            "familyName": family,
            "columnQualifier": {"rawValue": b64(qualifier)},
            "timestamp": {"rawTimestampMicros": ts},
            "input": {"intValue": str(number)},
        }
    }


def merge(family: str, number: int | None, qualifier: str = "c") -> dict:
    body: dict = {
        "familyName": family,
        "columnQualifier": {"rawValue": b64(qualifier)},
        "timestamp": {"rawTimestampMicros": "0"},
    }
    body["input"] = {} if number is None else {"intValue": str(number)}
    return {"mergeToCell": body}


async def mutate(google: Google, *mutations: dict, row: str = "r1") -> None:
    await google.ok(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {
            "rowKey": b64(row),
            "mutations": list(mutations),
        },
    )


async def state(google: Google, family: str, row: str = "r1") -> int:
    """The state of the aggregate cell of `family` in one row, as a signed number."""
    messages = await google.ok(
        "POST", f"{BASE}/{TABLE}:readRows", {"rows": {"rowKeys": [b64(row)]}}
    )
    values = [
        base64.b64decode(chunk["value"])
        for message in messages
        for chunk in message.get("chunks", [])
        if chunk.get("familyName") == family
    ]
    assert len(values) == 1 and len(values[0]) == 8, values
    return int.from_bytes(values[0], "big", signed=True)


async def test_sum_adds_each_input(google: Google) -> None:
    await make_world(google)
    await mutate(google, add("sum", 5))
    await mutate(google, add("sum", 7))
    assert await state(google, "sum") == 12


async def test_a_query_reads_an_aggregate_cell_as_an_int64(google: Google) -> None:
    # The SQL schema says Int64 for a cell of an aggregate family, and the value is the number.
    await make_world(google)
    await mutate(google, add("sum", 5))
    await mutate(google, add("sum", 7))
    messages = await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}:executeQuery",
        {"query": "SELECT _key, sum['c'] AS total FROM agg", "params": {}},
    )
    columns = messages[0]["metadata"]["protoSchema"]["columns"]
    assert columns[1]["name"] == "total"
    assert "int64Type" in columns[1]["type"]
    assert len(messages) >= 2


async def test_merge_adds_a_state(google: Google) -> None:
    await make_world(google)
    await mutate(google, add("sum", 10))
    await mutate(google, merge("sum", 3))
    assert await state(google, "sum") == 13


async def test_merge_of_null_has_no_effect(google: Google) -> None:
    await make_world(google)
    await mutate(google, add("sum", 10))
    await mutate(google, merge("sum", None))
    assert await state(google, "sum") == 10


async def test_max_keeps_the_larger(google: Google) -> None:
    await make_world(google)
    await mutate(google, add("mx", 4))
    await mutate(google, add("mx", 9))
    await mutate(google, add("mx", 2))
    assert await state(google, "mx") == 9


async def test_min_keeps_the_smaller(google: Google) -> None:
    await make_world(google)
    await mutate(google, add("mn", -2))
    await mutate(google, add("mn", 3))
    assert await state(google, "mn") == -2


async def test_sum_wraps_to_64_bits(google: Google) -> None:
    """The wrap is this server's rule; the cloud's overflow rule is not confirmed (see the docs)."""
    await make_world(google)
    await mutate(google, add("sum", 2**63 - 1))
    await mutate(google, add("sum", 1))
    assert await state(google, "sum") == -(2**63)


async def test_each_row_has_its_own_state(google: Google) -> None:
    await make_world(google)
    await mutate(google, add("sum", 1), row="r1")
    await mutate(google, add("sum", 100), row="r2")
    assert await state(google, "sum", "r1") == 1
    assert await state(google, "sum", "r2") == 100


async def test_add_to_a_raw_family_is_refused(google: Google) -> None:
    await make_world(google)
    status = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {
            "rowKey": b64("r1"),
            "mutations": [add("raw", 1)],
        },
    )
    assert status == "INVALID_ARGUMENT"


async def test_set_cell_into_an_aggregate_is_refused(google: Google) -> None:
    await make_world(google)
    status = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {
            "rowKey": b64("r1"),
            "mutations": [
                {
                    "setCell": {
                        "familyName": "sum",
                        "columnQualifier": b64("c"),
                        "timestampMicros": "0",
                        "value": b64("x"),
                    }
                }
            ],
        },
    )
    assert status == "INVALID_ARGUMENT"


async def test_timestamp_must_match_milliseconds(google: Google) -> None:
    await make_world(google)
    status = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {
            "rowKey": b64("r1"),
            "mutations": [add("sum", 1, ts="1500")],
        },
    )
    assert status == "INVALID_ARGUMENT"


async def test_input_must_be_an_int64(google: Google) -> None:
    await make_world(google)
    bad = {
        "addToCell": {
            "familyName": "sum",
            "columnQualifier": {"rawValue": b64("c")},
            "timestamp": {"rawTimestampMicros": "0"},
            "input": {"stringValue": "x"},
        }
    }
    assert (
        await google.refused(
            "POST", f"{BASE}/{TABLE}:mutateRow", {"rowKey": b64("r1"), "mutations": [bad]}
        )
        == "INVALID_ARGUMENT"
    )


async def test_add_of_null_is_refused(google: Google) -> None:
    await make_world(google)
    bad = {
        "addToCell": {
            "familyName": "sum",
            "columnQualifier": {"rawValue": b64("c")},
            "timestamp": {"rawTimestampMicros": "0"},
            "input": {},
        }
    }
    assert (
        await google.refused(
            "POST", f"{BASE}/{TABLE}:mutateRow", {"rowKey": b64("r1"), "mutations": [bad]}
        )
        == "INVALID_ARGUMENT"
    )


async def test_hyperloglog_family_is_refused(google: Google) -> None:
    await make_world(google)
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/tables",
        {
            "tableId": "hll",
            "table": {
                "columnFamilies": {
                    "u": {
                        "valueType": {
                            "aggregateType": {
                                "inputType": {"int64Type": {"encoding": {"bigEndianBytes": {}}}},
                                "hllppUniqueCount": {},
                            }
                        }
                    }
                }
            },
        },
    )
    assert status == "UNIMPLEMENTED"


async def test_ordered_code_encoding_is_refused(google: Google) -> None:
    await make_world(google)
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/tables",
        {
            "tableId": "ord",
            "table": {"columnFamilies": {"s": {"valueType": aggregate("sum", "orderedCodeBytes")}}},
        },
    )
    assert status == "UNIMPLEMENTED"


async def test_two_aggregators_are_refused(google: Google) -> None:
    await make_world(google)
    both = aggregate("sum")
    both["aggregateType"]["max"] = {}
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/tables",
        {
            "tableId": "two",
            "table": {"columnFamilies": {"s": {"valueType": both}}},
        },
    )
    assert status == "INVALID_ARGUMENT"


async def test_a_value_type_other_than_aggregate_is_refused(google: Google) -> None:
    await make_world(google)
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/tables",
        {
            "tableId": "bytes",
            "table": {
                "columnFamilies": {"s": {"valueType": {"bytesType": {"encoding": {"raw": {}}}}}}
            },
        },
    )
    assert status == "INVALID_ARGUMENT"


async def test_a_key_outside_its_prefix_is_denied(google: Google, limited_google: Google) -> None:
    await make_world(google)
    status = await limited_google.refused(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {
            "rowKey": b64("r1"),
            "mutations": [add("sum", 1)],
        },
    )
    assert status == "PERMISSION_DENIED"
