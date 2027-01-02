"""Firestore's query filters through runQuery on Postgres: each operator picks the documents it
says, a list operator needs an array, composite filters combine AND and OR and must not be empty
or nested past 20 levels, and an unknown operator or filter kind is refused by name."""

from typing import Any

from .data_google_support import DOCS, Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_firestore import create, num

RUN = f"/v1/{DOCS}:runQuery"


def field(path: str, op: str, value: dict[str, Any]) -> dict[str, Any]:
    return {"fieldFilter": {"field": {"fieldPath": path}, "op": op, "value": value}}


def unary(path: str, op: str) -> dict[str, Any]:
    return {"unaryFilter": {"field": {"fieldPath": path}, "op": op}}


def array_of(*items: dict[str, Any]) -> dict[str, Any]:
    return {"arrayValue": {"values": list(items)}}


async def seed(google: Google) -> None:
    await create(
        google,
        "f1",
        {"n": num(1), "tags": array_of({"stringValue": "x"}), "nul": {"nullValue": None}},
    )
    await create(google, "f2", {"n": num(2), "tags": {"stringValue": "plain"}})


async def names(google: Google, where: dict[str, Any]) -> list[str]:
    query = {"structuredQuery": {"from": [{"collectionId": "users"}], "where": where}}
    rows = await google.ok("POST", RUN, query)
    return sorted(row["document"]["name"].rsplit("/", 1)[1] for row in rows if "document" in row)


async def refused(google: Google, where: dict[str, Any]) -> str:
    return await google.refused(
        "POST", RUN, {"structuredQuery": {"from": [{"collectionId": "users"}], "where": where}}
    )


async def test_a_list_operator_needs_an_array_value(google: Google) -> None:
    await seed(google)
    for op in ("IN", "NOT_IN", "ARRAY_CONTAINS_ANY"):
        assert await refused(google, field("n", op, num(1))) == "INVALID_ARGUMENT"


async def test_array_operators_see_only_documents_that_hold_an_array(google: Google) -> None:
    await seed(google)
    any_of = field("tags", "ARRAY_CONTAINS_ANY", array_of({"stringValue": "x"}))
    assert await names(google, any_of) == ["f1"]
    contains = field("tags", "ARRAY_CONTAINS", {"stringValue": "x"})
    assert await names(google, contains) == ["f1"]


async def test_not_in_and_not_equal_keep_the_documents_that_differ(google: Google) -> None:
    await seed(google)
    not_in = field("n", "NOT_IN", array_of(num(1)))
    assert await names(google, not_in) == ["f2"]
    assert await names(google, field("n", "NOT_EQUAL", num(1))) == ["f2"]


async def test_a_path_through_a_number_finds_nothing(google: Google) -> None:
    await seed(google)
    assert await names(google, field("n.inner", "EQUAL", num(1))) == []


async def test_null_and_not_null_unary_filters(google: Google) -> None:
    await seed(google)
    assert await names(google, unary("nul", "IS_NULL")) == ["f1"]
    assert await names(google, unary("n", "IS_NOT_NULL")) == ["f1", "f2"]


async def test_an_or_composite_keeps_either_side(google: Google) -> None:
    await seed(google)
    either = {
        "compositeFilter": {
            "op": "OR",
            "filters": [field("n", "EQUAL", num(1)), field("n", "EQUAL", num(2))],
        }
    }
    assert await names(google, either) == ["f1", "f2"]


async def test_a_composite_needs_a_known_operator_and_filters(google: Google) -> None:
    await seed(google)
    xor = {"compositeFilter": {"op": "XOR", "filters": [field("n", "EQUAL", num(1))]}}
    assert await refused(google, xor) == "INVALID_ARGUMENT"
    empty = {"compositeFilter": {"op": "AND", "filters": []}}
    assert await refused(google, empty) == "INVALID_ARGUMENT"


async def test_a_composite_nested_deeper_than_twenty_levels_is_refused(google: Google) -> None:
    await seed(google)
    deep: dict[str, Any] = field("n", "EQUAL", num(1))
    for _ in range(21):
        deep = {"compositeFilter": {"op": "AND", "filters": [deep]}}
    assert await refused(google, deep) == "INVALID_ARGUMENT"


async def test_an_unknown_field_operator_or_unary_operator_is_refused(google: Google) -> None:
    await seed(google)
    assert await refused(google, field("n", "LIKE", num(1))) == "INVALID_ARGUMENT"
    assert await refused(google, unary("n", "IS_BLANK")) == "INVALID_ARGUMENT"


async def test_a_filter_that_is_none_of_the_three_kinds_is_refused(google: Google) -> None:
    await seed(google)
    assert await refused(google, {"other": {}}) == "INVALID_ARGUMENT"
    bad_path = field("n..x", "EQUAL", num(1))
    assert await refused(google, bad_path) == "INVALID_ARGUMENT"


async def test_a_field_path_is_a_name_or_dotted_names_with_closed_backquotes(
    google: Google,
) -> None:
    await seed(google)
    assert await refused(google, field("", "EQUAL", num(1))) == "INVALID_ARGUMENT"
    assert await refused(google, field("`n", "EQUAL", num(1))) == "INVALID_ARGUMENT"
    assert await names(google, field("`n`", "EQUAL", num(1))) == ["f1"]


async def test_nan_and_not_nan_unary_filters_see_only_doubles(google: Google) -> None:
    await create(google, "nan1", {"d": {"doubleValue": "NaN"}})
    await create(google, "two", {"d": {"doubleValue": 2.5}})
    await create(google, "int1", {"d": num(1)})
    assert await names(google, unary("d", "IS_NAN")) == ["nan1"]
    assert await names(google, unary("d", "IS_NOT_NAN")) == ["int1", "two"]


async def test_an_inequality_matches_only_values_of_its_own_type(google: Google) -> None:
    await seed(google)
    assert await names(google, field("tags", "NOT_EQUAL", num(1))) == []
    assert await names(google, field("tags", "LESS_THAN", num(5))) == []
    assert await names(google, field("n", "GREATER_THAN", num(1))) == ["f2"]
