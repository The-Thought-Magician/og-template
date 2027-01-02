"""Firestore's values through the document door, on Postgres: each stored type is kept in its JSON
form, and a value of the wrong shape is a 400 that names nothing stored. A null, a special double,
a byte string, a reference and a geo point come back as the API gives them."""

from .data_google_support import DOCS, Google, google, google_on, limited_google  # noqa: F401

USERS = f"{DOCS}/users"


async def create(google: Google, doc_id: str, fields: dict) -> dict:
    return await google.ok("POST", f"/v1/{USERS}", {"fields": fields}, f"documentId={doc_id}")


async def refused_with(google: Google, doc_id: str, value: dict) -> str:
    return await google.refused(
        "POST", f"/v1/{USERS}", {"fields": {"v": value}}, f"documentId={doc_id}"
    )


async def test_a_null_value_is_kept_and_read_back(google: Google) -> None:
    made = await create(google, "nv1", {"v": {"nullValue": None}})
    assert made["fields"]["v"] == {"nullValue": None}


async def test_a_boolean_is_kept_and_read_back(google: Google) -> None:
    made = await create(
        google, "bool2", {"on": {"booleanValue": True}, "off": {"booleanValue": False}}
    )
    assert made["fields"]["on"] == {"booleanValue": True}
    assert made["fields"]["off"] == {"booleanValue": False}


async def test_a_special_double_is_kept_as_its_text(google: Google) -> None:
    made = await create(
        google, "nan1", {"v": {"doubleValue": "NaN"}, "w": {"doubleValue": "-Infinity"}}
    )
    assert made["fields"]["v"] == {"doubleValue": "NaN"}
    assert made["fields"]["w"] == {"doubleValue": "-Infinity"}


async def test_a_double_that_is_text_but_not_special_is_a_400(google: Google) -> None:
    assert await refused_with(google, "dbl1", {"doubleValue": "x"}) == "INVALID_ARGUMENT"


async def test_an_integer_that_is_not_digits_is_a_400(google: Google) -> None:
    assert await refused_with(google, "int1", {"integerValue": "12x"}) == "INVALID_ARGUMENT"


async def test_a_boolean_that_is_not_true_or_false_is_a_400(google: Google) -> None:
    assert await refused_with(google, "bool1", {"booleanValue": "yes"}) == "INVALID_ARGUMENT"


async def test_a_string_value_that_is_a_number_is_a_400(google: Google) -> None:
    assert await refused_with(google, "str1", {"stringValue": 5}) == "INVALID_ARGUMENT"


async def test_bytes_are_kept_as_canonical_base64(google: Google) -> None:
    made = await create(google, "bytes1", {"v": {"bytesValue": "AQI"}})
    assert made["fields"]["v"] == {"bytesValue": "AQI="}


async def test_a_reference_must_be_a_document_path(google: Google) -> None:
    assert await refused_with(google, "ref1", {"referenceValue": "users/x"}) == "INVALID_ARGUMENT"
    path = f"{DOCS}/users/x"
    made = await create(google, "ref2", {"v": {"referenceValue": path}})
    assert made["fields"]["v"] == {"referenceValue": path}


async def test_a_geo_point_is_kept_and_its_range_is_checked(google: Google) -> None:
    point = {"geoPointValue": {"latitude": 1.5, "longitude": -2}}
    made = await create(google, "geo1", {"v": point})
    assert made["fields"]["v"] == {"geoPointValue": {"latitude": 1.5, "longitude": -2.0}}
    assert await refused_with(google, "geo2", {"geoPointValue": {"latitude": 91}}) == (
        "INVALID_ARGUMENT"
    )
    assert await refused_with(google, "geo3", {"geoPointValue": {"longitude": 181}}) == (
        "INVALID_ARGUMENT"
    )
    assert await refused_with(google, "geo4", {"geoPointValue": 5}) == "INVALID_ARGUMENT"


async def test_a_map_whose_fields_are_not_a_map_is_a_400(google: Google) -> None:
    assert await refused_with(google, "map1", {"mapValue": {"fields": 5}}) == "INVALID_ARGUMENT"


async def test_a_value_with_no_known_type_is_a_400(google: Google) -> None:
    assert await refused_with(google, "kind1", {"functionValue": {}}) == "INVALID_ARGUMENT"


async def test_a_value_of_two_types_is_a_400(google: Google) -> None:
    both = {"integerValue": "1", "stringValue": "a"}
    assert await refused_with(google, "two1", both) == "INVALID_ARGUMENT"


async def test_a_geo_point_with_text_coordinates_is_a_400(google: Google) -> None:
    point = {"geoPointValue": {"latitude": "north", "longitude": 0}}
    assert await refused_with(google, "geo5", point) == "INVALID_ARGUMENT"


async def test_an_array_whose_values_are_not_a_list_is_a_400(google: Google) -> None:
    assert await refused_with(google, "arr9", {"arrayValue": {"values": 5}}) == "INVALID_ARGUMENT"
    assert await refused_with(google, "arr8", {"arrayValue": 5}) == "INVALID_ARGUMENT"


async def test_a_map_whose_body_is_not_an_object_is_a_400(google: Google) -> None:
    assert await refused_with(google, "map9", {"mapValue": "x"}) == "INVALID_ARGUMENT"


async def test_a_map_with_no_body_is_an_empty_map(google: Google) -> None:
    made = await create(google, "map10", {"v": {"mapValue": None}})
    assert made["fields"]["v"] == {"mapValue": {"fields": {}}}
