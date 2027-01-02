"""Firestore's field transforms through the commit door, on Postgres: an increment on a missing or
text field sets the operand, a double adds to an integer, a nested path makes its maps, the
maximum and minimum keep the larger or smaller value of the same type (timestamps, bytes, geo
points, arrays and maps compare by Firestore's order), the array transforms keep each element
once and return null, and a transform that is unknown or has a bad server value is a 400."""

from .data_google_support import DB, DOCS, Google, google, google_on, limited_google  # noqa: F401

USERS = f"{DOCS}/users"


def num(value: int) -> dict:
    return {"integerValue": str(value)}


def text(value: str) -> dict:
    return {"stringValue": value}


async def create(google: Google, doc_id: str, fields: dict) -> None:
    await google.ok("POST", f"/v1/{USERS}", {"fields": fields}, f"documentId={doc_id}")


async def transform(google: Google, doc_id: str, *transforms: dict) -> dict:
    body = {"transform": {"document": f"{USERS}/{doc_id}", "fieldTransforms": list(transforms)}}
    return await google.ok("POST", f"/v1/{DB}/documents:commit", {"writes": [body]})


async def field(google: Google, doc_id: str, name: str) -> dict:
    return (await google.ok("GET", f"/v1/{USERS}/{doc_id}"))["fields"][name]


async def test_an_increment_of_a_missing_field_sets_the_operand(google: Google) -> None:
    await create(google, "inc1", {})
    await transform(google, "inc1", {"fieldPath": "n", "increment": num(5)})
    assert await field(google, "inc1", "n") == num(5)


async def test_an_increment_of_a_text_field_replaces_it_with_the_operand(google: Google) -> None:
    await create(google, "inc2", {"n": text("x")})
    await transform(google, "inc2", {"fieldPath": "n", "increment": num(3)})
    assert await field(google, "inc2", "n") == num(3)


async def test_an_increment_by_a_double_gives_a_double(google: Google) -> None:
    await create(google, "inc3", {"n": num(2)})
    await transform(google, "inc3", {"fieldPath": "n", "increment": {"doubleValue": 0.5}})
    assert await field(google, "inc3", "n") == {"doubleValue": 2.5}


async def test_a_nested_increment_makes_the_maps_it_needs(google: Google) -> None:
    await create(google, "nest1", {})
    await transform(google, "nest1", {"fieldPath": "a.b.c", "increment": num(1)})
    got = await field(google, "nest1", "a")
    assert got == {"mapValue": {"fields": {"b": {"mapValue": {"fields": {"c": num(1)}}}}}}


async def test_a_nested_increment_keeps_the_fields_of_the_map_it_enters(google: Google) -> None:
    await create(google, "nest3", {"a": {"mapValue": {"fields": {"x": num(1)}}}})
    await transform(google, "nest3", {"fieldPath": "a.b", "increment": num(2)})
    fields = (await field(google, "nest3", "a"))["mapValue"]["fields"]
    assert fields == {"x": num(1), "b": num(2)}


async def test_a_nested_path_through_a_number_replaces_the_number_with_a_map(
    google: Google,
) -> None:
    await create(google, "nest2", {"a": num(7)})
    await transform(google, "nest2", {"fieldPath": "a.b", "increment": num(2)})
    assert await field(google, "nest2", "a") == {"mapValue": {"fields": {"b": num(2)}}}


async def test_maximum_and_minimum_keep_the_larger_and_the_smaller(google: Google) -> None:
    await create(google, "mm1", {"m": num(5)})
    await transform(google, "mm1", {"fieldPath": "m", "maximum": num(3)})
    assert await field(google, "mm1", "m") == num(5)
    await transform(google, "mm1", {"fieldPath": "m", "maximum": num(9)})
    assert await field(google, "mm1", "m") == num(9)
    await transform(google, "mm1", {"fieldPath": "m", "minimum": num(2)})
    assert await field(google, "mm1", "m") == num(2)


async def test_maximum_of_a_missing_or_text_field_is_the_operand(google: Google) -> None:
    await create(google, "mm2", {"t": text("word")})
    await transform(google, "mm2", {"fieldPath": "gone", "maximum": num(4)})
    await transform(google, "mm2", {"fieldPath": "t", "maximum": num(4)})
    assert await field(google, "mm2", "gone") == num(4)
    assert await field(google, "mm2", "t") == num(4)


async def test_maximum_of_an_integer_and_a_larger_double_is_the_double(google: Google) -> None:
    await create(google, "mm3", {"m": num(5)})
    await transform(google, "mm3", {"fieldPath": "m", "maximum": {"doubleValue": 5.5}})
    assert await field(google, "mm3", "m") == {"doubleValue": 5.5}


async def test_maximum_of_timestamps_keeps_the_later_one(google: Google) -> None:
    early = "2026-01-01T00:00:00Z"
    late = "2026-06-01T00:00:00Z"
    await create(google, "ts1", {"t": {"timestampValue": early}})
    await transform(google, "ts1", {"fieldPath": "t", "maximum": {"timestampValue": late}})
    assert await field(google, "ts1", "t") == {"timestampValue": "2026-06-01T00:00:00.000000Z"}
    await transform(google, "ts1", {"fieldPath": "t", "minimum": {"timestampValue": early}})
    assert await field(google, "ts1", "t") == {"timestampValue": "2026-01-01T00:00:00.000000Z"}


async def test_maximum_of_bytes_keeps_the_greater_bytes(google: Google) -> None:
    await create(google, "by1", {"b": {"bytesValue": "AQ=="}})
    await transform(google, "by1", {"fieldPath": "b", "maximum": {"bytesValue": "Ag=="}})
    assert await field(google, "by1", "b") == {"bytesValue": "Ag=="}


async def test_maximum_of_geo_points_keeps_the_northern_one(google: Google) -> None:
    south = {"geoPointValue": {"latitude": 1, "longitude": 1}}
    north = {"geoPointValue": {"latitude": 2, "longitude": 0}}
    await create(google, "geo1", {"g": south})
    await transform(google, "geo1", {"fieldPath": "g", "maximum": north})
    assert await field(google, "geo1", "g") == north


async def test_maximum_of_arrays_and_maps_compares_their_contents(google: Google) -> None:
    await create(
        google,
        "cmp1",
        {
            "arr": {"arrayValue": {"values": [num(1)]}},
            "map": {"mapValue": {"fields": {"x": num(1)}}},
        },
    )
    longer = {"arrayValue": {"values": [num(1), num(2)]}}
    bigger = {"mapValue": {"fields": {"x": num(2)}}}
    await transform(
        google,
        "cmp1",
        {"fieldPath": "arr", "maximum": longer},
        {"fieldPath": "map", "maximum": bigger},
    )
    assert await field(google, "cmp1", "arr") == longer
    assert await field(google, "cmp1", "map") == bigger


async def test_append_missing_elements_adds_only_the_new_ones_and_returns_null(
    google: Google,
) -> None:
    await create(google, "arr1", {"tags": {"arrayValue": {"values": [text("a")]}}})
    body = {"fieldPath": "tags", "appendMissingElements": {"values": [text("a"), text("b")]}}
    made = await transform(google, "arr1", body)
    assert made["writeResults"][0]["transformResults"] == [{"nullValue": None}]
    values = (await field(google, "arr1", "tags"))["arrayValue"]["values"]
    assert values == [text("a"), text("b")]


async def test_append_missing_elements_to_a_missing_field_makes_the_array(
    google: Google,
) -> None:
    await create(google, "arr2", {})
    body = {"fieldPath": "tags", "appendMissingElements": {"values": [text("x")]}}
    await transform(google, "arr2", body)
    assert await field(google, "arr2", "tags") == {"arrayValue": {"values": [text("x")]}}


async def test_remove_all_from_array_drops_every_copy_and_returns_null(google: Google) -> None:
    values = [text("a"), text("b"), text("a"), text("c")]
    await create(google, "arr3", {"tags": {"arrayValue": {"values": values}}})
    body = {"fieldPath": "tags", "removeAllFromArray": {"values": [text("a")]}}
    made = await transform(google, "arr3", body)
    assert made["writeResults"][0]["transformResults"] == [{"nullValue": None}]
    kept = (await field(google, "arr3", "tags"))["arrayValue"]["values"]
    assert kept == [text("b"), text("c")]


async def test_remove_all_from_a_missing_field_leaves_an_empty_array(google: Google) -> None:
    await create(google, "arr4", {})
    body = {"fieldPath": "tags", "removeAllFromArray": {"values": [text("a")]}}
    await transform(google, "arr4", body)
    assert await field(google, "arr4", "tags") == {"arrayValue": {"values": []}}


async def test_a_server_value_other_than_request_time_is_a_400(google: Google) -> None:
    await create(google, "srv1", {})
    transform_body = {"fieldPath": "when", "setToServerValue": "LATER"}
    writes = [{"transform": {"document": f"{USERS}/srv1", "fieldTransforms": [transform_body]}}]
    refused = await google.refused("POST", f"/v1/{DB}/documents:commit", {"writes": writes})
    assert refused == "INVALID_ARGUMENT"


async def test_a_transform_with_no_known_kind_is_a_400(google: Google) -> None:
    await create(google, "srv2", {})
    body = {"fieldPath": "n", "multiply": num(2)}
    refused = await google.refused(
        "POST",
        f"/v1/{DB}/documents:commit",
        {"writes": [{"transform": {"document": f"{USERS}/srv2", "fieldTransforms": [body]}}]},
    )
    assert refused == "INVALID_ARGUMENT"


async def test_an_array_transform_whose_values_are_not_a_list_is_a_400(google: Google) -> None:
    await create(google, "arr5", {"tags": {"arrayValue": {"values": [text("a")]}}})
    for kind, operand in (("appendMissingElements", 5), ("removeAllFromArray", "x")):
        body = {"fieldPath": "tags", kind: operand}
        refused = await google.refused(
            "POST",
            f"/v1/{DB}/documents:commit",
            {"writes": [{"transform": {"document": f"{USERS}/arr5", "fieldTransforms": [body]}}]},
        )
        assert refused == "INVALID_ARGUMENT"
