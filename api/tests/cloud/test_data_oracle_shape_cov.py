"""The value and key checks of Oracle NoSQL over the JSON door: each column type takes the values
its type allows and refuses the rest with its own sentence, a binary value is base64 of the right
length, an enum or a record takes only its own values and fields, and a key in a query string is
read by the column's type, once per column, with a sentence for each way it can be wrong."""

from typing import Any

import httpx

from .test_data_oracle_borneo import COMPARTMENT, KEY, Borneo, borneo  # noqa: F401
from .test_data_oracle_review import send

VALUES_DDL = (
    "CREATE TABLE vals (id INTEGER, flag BOOLEAN, num NUMBER, bin BINARY, "
    "fixed FIXED_BINARY(4), ts TIMESTAMP, kind ENUM('red', 'blue'), tags ARRAY(INTEGER), "
    "scores MAP(NUMBER), pt RECORD(x INTEGER, label STRING), doc JSON, PRIMARY KEY (id))"
)


def rows(table: str) -> str:
    return f"/20190828/tables/{table}/rows?compartmentId={COMPARTMENT}"


async def make(api: Borneo, name: str, ddl: str) -> None:
    body = {"name": name, "compartmentId": COMPARTMENT, "ddlStatement": ddl}
    made = await send(api, KEY, api.private, "POST", "/20190828/tables", body)
    assert made.status_code == 200, made.text


async def put(api: Borneo, table: str, value: dict[str, Any]) -> httpx.Response:
    return await send(api, KEY, api.private, "PUT", rows(table), {"value": value})


async def get(api: Borneo, table: str, query: str) -> httpx.Response:
    return await send(api, KEY, api.private, "GET", f"{rows(table)}&{query}")


def assert_refused(response: httpx.Response, message: str) -> None:
    assert response.status_code == 400, response.text
    assert response.json() == {"code": "InvalidParameter", "message": message}


async def test_a_boolean_column_takes_only_true_or_false(borneo: Borneo) -> None:
    await make(borneo, "vals", VALUES_DDL)
    assert_refused(
        await put(borneo, "vals", {"id": 1, "flag": "yes"}),
        "A BOOLEAN value must be true or false.",
    )
    assert (await put(borneo, "vals", {"id": 2, "flag": True})).status_code == 200
    got = await get(borneo, "vals", "key=id:2")
    assert got.json()["value"]["flag"] is True


async def test_a_number_column_takes_a_number_and_not_a_boolean(borneo: Borneo) -> None:
    await make(borneo, "vals", VALUES_DDL)
    for value in ("x", True):
        assert_refused(
            await put(borneo, "vals", {"id": 1, "num": value}),
            "A NUMBER value must be a number.",
        )


async def test_a_key_column_cannot_be_null_in_a_row(borneo: Borneo) -> None:
    await make(borneo, "vals", VALUES_DDL)
    assert_refused(await put(borneo, "vals", {"id": None}), "A key column cannot be null.")


async def test_a_binary_column_takes_base64_and_a_fixed_one_its_exact_length(
    borneo: Borneo,
) -> None:
    await make(borneo, "vals", VALUES_DDL)
    assert_refused(
        await put(borneo, "vals", {"id": 1, "bin": "!!"}),
        "A binary value must be base64 text.",
    )
    assert_refused(
        await put(borneo, "vals", {"id": 1, "bin": 5}),
        "A string value must be a JSON string.",
    )
    assert_refused(
        await put(borneo, "vals", {"id": 1, "fixed": "AAAA"}),
        "A FIXED_BINARY value has the wrong length.",
    )
    stored = await put(borneo, "vals", {"id": 1, "fixed": "YWJjZA=="})
    assert stored.status_code == 200, stored.text
    got = await get(borneo, "vals", "key=id:1")
    assert got.json()["value"]["fixed"] == "YWJjZA=="


async def test_a_timestamp_column_keeps_the_text_it_is_given(borneo: Borneo) -> None:
    await make(borneo, "vals", VALUES_DDL)
    stamp = "2027-01-01T00:00:00Z"
    assert (await put(borneo, "vals", {"id": 3, "ts": stamp})).status_code == 200
    assert (await get(borneo, "vals", "key=id:3")).json()["value"]["ts"] == stamp


async def test_an_enum_column_takes_one_of_its_values(borneo: Borneo) -> None:
    await make(borneo, "vals", VALUES_DDL)
    assert_refused(
        await put(borneo, "vals", {"id": 1, "kind": "green"}),
        "An ENUM value is not one of the values of its column.",
    )
    assert (await put(borneo, "vals", {"id": 1, "kind": "red"})).status_code == 200


async def test_an_array_column_takes_a_list_of_its_type_with_null_items(borneo: Borneo) -> None:
    await make(borneo, "vals", VALUES_DDL)
    assert_refused(
        await put(borneo, "vals", {"id": 1, "tags": 5}),
        "An ARRAY value must be a JSON array.",
    )
    assert_refused(
        await put(borneo, "vals", {"id": 1, "tags": [1, "x"]}),
        "A INTEGER value must be a whole number in its range.",
    )
    assert (await put(borneo, "vals", {"id": 1, "tags": [1, None]})).status_code == 200


async def test_a_map_column_takes_an_object_of_its_type(borneo: Borneo) -> None:
    await make(borneo, "vals", VALUES_DDL)
    assert_refused(
        await put(borneo, "vals", {"id": 1, "scores": [1]}),
        "A MAP value must be a JSON object.",
    )
    assert_refused(
        await put(borneo, "vals", {"id": 1, "scores": {"a": "x"}}),
        "A NUMBER value must be a number.",
    )


async def test_a_record_column_takes_only_its_own_fields(borneo: Borneo) -> None:
    await make(borneo, "vals", VALUES_DDL)
    assert_refused(
        await put(borneo, "vals", {"id": 1, "pt": 5}),
        "A RECORD value must be a JSON object.",
    )
    assert_refused(
        await put(borneo, "vals", {"id": 1, "pt": {"z": 1}}),
        "A RECORD value has a field its type does not have.",
    )
    assert_refused(
        await put(borneo, "vals", {"id": 1, "pt": {"x": "bad"}}),
        "A INTEGER value must be a whole number in its range.",
    )
    assert (await put(borneo, "vals", {"id": 1, "pt": {"x": 1, "label": "a"}})).status_code == 200


async def test_a_key_in_the_query_is_column_colon_value_once_per_column(borneo: Borneo) -> None:
    await make(borneo, "vals", VALUES_DDL)
    message = "A key must be column:value for a column of the primary key."
    assert_refused(await get(borneo, "vals", "key=id"), message)
    assert_refused(await get(borneo, "vals", "key=ghost:1"), message)
    assert_refused(await get(borneo, "vals", "key=id:1&key=id:2"), "The key names id twice.")
    assert_refused(await get(borneo, "vals", "key=id:abc"), "A numeric key value is not a number.")
    assert_refused(await get(borneo, "vals", "key=id:1.5"), "A numeric key value is not a number.")
    absent = await get(borneo, "vals", "key=id:1")
    assert absent.status_code == 200
    assert "value" not in absent.json()


async def test_a_boolean_or_number_key_is_read_from_its_text(borneo: Borneo) -> None:
    await make(borneo, "flags", "CREATE TABLE flags (b BOOLEAN, PRIMARY KEY (b))")
    assert (await put(borneo, "flags", {"b": True})).status_code == 200
    found = await get(borneo, "flags", "key=b:true")
    assert found.json()["value"] == {"b": True}
    assert_refused(
        await get(borneo, "flags", "key=b:maybe"), "A boolean key value is true or false."
    )
    await make(borneo, "nums", "CREATE TABLE nums (n NUMBER, PRIMARY KEY (n))")
    assert (await get(borneo, "nums", "key=n:2.5")).status_code == 200
    assert_refused(await get(borneo, "nums", "key=n:x"), "A numeric key value is not a number.")


async def test_a_key_on_a_column_of_a_type_that_cannot_key_is_refused(borneo: Borneo) -> None:
    await make(borneo, "vals", VALUES_DDL)
    assert_refused(
        await get(borneo, "vals", "key=doc:1"),
        "That column type cannot be a key value in a query string.",
    )


async def test_a_key_that_names_a_column_which_is_not_the_key_is_refused(borneo: Borneo) -> None:
    await make(borneo, "vals", VALUES_DDL)
    assert_refused(
        await get(borneo, "vals", "key=num:1"),
        "The key needs every column of the primary key, and no other.",
    )
