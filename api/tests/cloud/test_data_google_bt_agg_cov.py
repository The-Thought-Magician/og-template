"""Bigtable's aggregate families, the refusals the other tests do not reach: a mutation into a
family that does not exist, an aggregate value type that names no aggregator or an unknown
input encoding, a column qualifier or a timestamp of the wrong shape, a negative timestamp,
and an Int64 input outside its range. Each refusal is an INVALID_ARGUMENT, and the cell is
not changed."""

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_aggregate import BASE, INSTANCE, TABLE, add, b64, make_world, mutate, state


def one_mutation(**fields: object) -> dict:
    """An AddToCell into the family `sum` of row r1, with the fields given changed."""
    body: dict = {
        "familyName": "sum",
        "columnQualifier": {"rawValue": b64("c")},
        "timestamp": {"rawTimestampMicros": "0"},
        "input": {"intValue": "1"},
    }
    body.update(fields)
    return {"addToCell": body}


async def refuse_mutation(google: Google, mutation: dict) -> str:
    return await google.refused(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {"rowKey": b64("r1"), "mutations": [mutation]},
    )


async def test_add_into_a_family_that_does_not_exist_is_refused(google: Google) -> None:
    await make_world(google)
    refused = await refuse_mutation(google, one_mutation(familyName="nowhere"))
    assert refused == "INVALID_ARGUMENT"


async def test_an_add_that_is_refused_leaves_the_aggregate_as_it_was(google: Google) -> None:
    await make_world(google)
    await mutate(google, add("sum", 5))
    await refuse_mutation(google, one_mutation(timestamp="0"))
    assert await state(google, "sum") == 5


async def test_a_column_qualifier_must_be_a_raw_value(google: Google) -> None:
    await make_world(google)
    refused = await refuse_mutation(google, one_mutation(columnQualifier=b64("c")))
    assert refused == "INVALID_ARGUMENT"


async def test_a_timestamp_must_be_a_raw_timestamp(google: Google) -> None:
    await make_world(google)
    refused = await refuse_mutation(google, one_mutation(timestamp="0"))
    assert refused == "INVALID_ARGUMENT"


async def test_a_timestamp_of_zero_may_be_left_out_as_the_default(google: Google) -> None:
    # The official clients leave out a zero field, so a timestamp {} is the timestamp 0.
    await make_world(google)
    body = {"rowKey": b64("r1"), "mutations": [one_mutation(timestamp={})]}
    sent = await google.ok("POST", f"{BASE}/{TABLE}:mutateRow", body)
    assert sent == {}


async def test_a_negative_timestamp_is_refused(google: Google) -> None:
    await make_world(google)
    refused = await refuse_mutation(google, one_mutation(timestamp={"rawTimestampMicros": "-1"}))
    assert refused == "INVALID_ARGUMENT"


async def test_an_int64_input_outside_its_range_is_refused(google: Google) -> None:
    await make_world(google)
    too_big = {"intValue": str(2**63)}
    assert await refuse_mutation(google, one_mutation(input=too_big)) == "INVALID_ARGUMENT"
    too_small = {"intValue": str(-(2**63) - 1)}
    assert await refuse_mutation(google, one_mutation(input=too_small)) == "INVALID_ARGUMENT"


async def test_an_aggregate_value_type_names_its_aggregator(google: Google) -> None:
    await make_world(google)
    spec = {"aggregateType": "sum"}
    body = {"tableId": "odd", "table": {"columnFamilies": {"cf": {"valueType": spec}}}}
    assert await google.refused("POST", f"{BASE}/{INSTANCE}/tables", body) == ("INVALID_ARGUMENT")


async def test_an_aggregate_input_needs_a_known_encoding(google: Google) -> None:
    await make_world(google)
    spec = {
        "aggregateType": {
            "sum": {},
            "inputType": {"int64Type": {"encoding": {"someOtherBytes": {}}}},
        }
    }
    body = {"tableId": "odd", "table": {"columnFamilies": {"cf": {"valueType": spec}}}}
    assert await google.refused("POST", f"{BASE}/{INSTANCE}/tables", body) == ("INVALID_ARGUMENT")
