"""DynamoDB PartiQL through the server's own routes: the four statement forms, their WHERE clauses,
the batch and transaction calls, and the parser's refusals. Statements are read by our own parser,
never run as SQL."""

from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.data.settings_amazon import dynamo_settings

from .amazon_dynamo_support import call, create
from .conftest import SECRET, Aws


@pytest.fixture
def dynamo_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DYNAMO_ENABLED", "true")
    dynamo_settings.cache_clear()
    yield
    dynamo_settings.cache_clear()


@pytest.fixture
async def dyn(cloud: FastAPI, dynamo_on: None) -> AsyncIterator[Aws]:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "dyn-key", "dyn-key-secret", table_prefix="dyn-")
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Aws(http, "dyn-key", "dyn-key-secret")


async def sql(aws: Aws, statement: str, **extra: Any) -> httpx.Response:
    return await call(aws, "ExecuteStatement", Statement=statement, **extra)


async def seed(aws: Aws, name: str = "dyn-pq") -> None:
    await create(aws, name)
    for item_id, value, number in (("a", "apple", 1), ("b", "banana", 2), ("c", "cherry", 3)):
        response = await sql(
            aws,
            f"INSERT INTO \"{name}\" VALUE {{'id': '{item_id}', 'v': '{value}', 'n': {number}}}",
        )
        assert response.status_code == 200, response.text


async def ids(aws: Aws, statement: str, **extra: Any) -> list[str]:
    response = await sql(aws, statement, **extra)
    assert response.status_code == 200, response.text
    return sorted(item["id"]["S"] for item in response.json()["Items"])


async def test_select_by_key_and_by_scan(dyn: Aws) -> None:
    await seed(dyn)
    one = await sql(dyn, "SELECT * FROM \"dyn-pq\" WHERE id = 'a'")
    assert one.json()["Items"] == [{"id": {"S": "a"}, "v": {"S": "apple"}, "n": {"N": "1"}}]
    missing = await sql(dyn, "SELECT * FROM \"dyn-pq\" WHERE id = 'zzz'")
    assert missing.json()["Items"] == []
    wrong_extra = await sql(dyn, "SELECT * FROM \"dyn-pq\" WHERE id = 'a' AND v = 'pear'")
    assert wrong_extra.json()["Items"] == []
    right_extra = await sql(dyn, "SELECT * FROM \"dyn-pq\" WHERE id = 'a' AND v = 'apple'")
    assert len(right_extra.json()["Items"]) == 1


async def test_select_projects_named_attributes(dyn: Aws) -> None:
    await seed(dyn)
    response = await sql(dyn, "SELECT id, v FROM \"dyn-pq\" WHERE id = 'b'")
    assert response.json()["Items"] == [{"id": {"S": "b"}, "v": {"S": "banana"}}]
    scanned = await sql(dyn, 'SELECT v FROM "dyn-pq"')
    assert sorted(item["v"]["S"] for item in scanned.json()["Items"]) == [
        "apple",
        "banana",
        "cherry",
    ]


@pytest.mark.parametrize(
    ("where", "expected"),
    [
        ("v <> 'apple'", ["b", "c"]),
        ("n < 2", ["a"]),
        ("n <= 2", ["a", "b"]),
        ("n > 1", ["b", "c"]),
        ("n >= 3", ["c"]),
        ("v > 'apple'", ["b", "c"]),
        ("v >= 'banana'", ["b", "c"]),
        ("v < 'banana'", ["a"]),
        ("v <= 'banana'", ["a", "b"]),
        ("v = ?", ["a"]),
        ("n = 1 AND v <> 'x'", ["a"]),
        ("n > 'text'", []),
        ("missing = 1", []),
        ("missing <> 1", []),
    ],
)
async def test_where_comparisons_in_a_scan(dyn: Aws, where: str, expected: list[str]) -> None:
    await seed(dyn)
    params = [{"S": "apple"}] if "?" in where else None
    extra = {"Parameters": params} if params else {}
    assert await ids(dyn, f'SELECT * FROM "dyn-pq" WHERE {where}', **extra) == expected


async def test_select_with_a_mixed_type_comparison_finds_nothing(dyn: Aws) -> None:
    await seed(dyn)
    assert await ids(dyn, 'SELECT * FROM "dyn-pq" WHERE v > 3') == []


async def test_a_bad_parameter_value_is_refused(dyn: Aws) -> None:
    await seed(dyn)
    response = await sql(
        dyn,
        'SELECT * FROM "dyn-pq" WHERE v = ?',
        Parameters=[{"X": 1}],
    )
    assert response.status_code == 400
    assert response.json()["__type"].endswith("ValidationException")


async def test_insert_takes_every_literal_form(dyn: Aws) -> None:
    await create(dyn, "dyn-forms")
    statement = (
        "INSERT INTO \"dyn-forms\" VALUE {'id': 'f', 'flag': TRUE, 'off': FALSE, "
        "'nothing': NULL, 'n': 1.5, 'list': [1, 'x', [2]], 'map': {'k': 'v', 'e': {}}}"
    )
    assert (await sql(dyn, statement)).status_code == 200
    got = await call(dyn, "GetItem", TableName="dyn-forms", Key={"id": {"S": "f"}})
    item = got.json()["Item"]
    assert item["flag"] == {"BOOL": True}
    assert item["off"] == {"BOOL": False}
    assert item["nothing"] == {"NULL": True}
    assert item["n"] == {"N": "1.5"}
    assert item["list"] == {
        "L": [{"N": "1"}, {"S": "x"}, {"L": [{"N": "2"}]}],
    }
    assert item["map"] == {"M": {"k": {"S": "v"}, "e": {"M": {}}}}


async def test_literals_work_in_where_clauses(dyn: Aws) -> None:
    await create(dyn, "dyn-literals")
    await sql(dyn, "INSERT INTO \"dyn-literals\" VALUE {'id': 'x', 'on': TRUE, 'gone': NULL}")
    await sql(dyn, "INSERT INTO \"dyn-literals\" VALUE {'id': 'y', 'on': FALSE, 'gone': 1}")
    assert await ids(dyn, 'SELECT * FROM "dyn-literals" WHERE on = TRUE') == ["x"]
    assert await ids(dyn, 'SELECT * FROM "dyn-literals" WHERE gone = NULL') == ["x"]


async def test_insert_of_an_existing_key_is_a_duplicate(dyn: Aws) -> None:
    await seed(dyn)
    response = await sql(dyn, "INSERT INTO \"dyn-pq\" VALUE {'id': 'a', 'v': 'again'}")
    assert response.status_code == 400
    assert response.json()["__type"].endswith("DuplicateItemException")


async def test_insert_needs_a_struct(dyn: Aws) -> None:
    await create(dyn, "dyn-struct")
    response = await sql(dyn, "INSERT INTO \"dyn-struct\" VALUE 'text'")
    assert response.status_code == 400
    assert "INSERT VALUE needs a struct" in response.json()["message"]


async def test_update_sets_and_removes_attributes(dyn: Aws) -> None:
    await seed(dyn)
    response = await sql(
        dyn,
        "UPDATE \"dyn-pq\" SET v = 'avocado', extra = TRUE REMOVE n WHERE id = 'a'",
    )
    assert response.status_code == 200, response.text
    got = await call(dyn, "GetItem", TableName="dyn-pq", Key={"id": {"S": "a"}})
    assert got.json()["Item"] == {"id": {"S": "a"}, "v": {"S": "avocado"}, "extra": {"BOOL": True}}


async def test_update_of_a_missing_row_creates_it(dyn: Aws) -> None:
    await create(dyn, "dyn-upsert")
    response = await sql(dyn, "UPDATE \"dyn-upsert\" SET v = 'new' WHERE id = 'n1'")
    assert response.status_code == 200, response.text
    got = await call(dyn, "GetItem", TableName="dyn-upsert", Key={"id": {"S": "n1"}})
    assert got.json()["Item"] == {"id": {"S": "n1"}, "v": {"S": "new"}}


async def test_update_that_breaks_a_value_leaves_no_empty_row(dyn: Aws) -> None:
    await create(dyn, "dyn-broken")
    too_big = "1" * 40
    response = await sql(dyn, f"UPDATE \"dyn-broken\" SET n = {too_big} WHERE id = 'ghost'")
    assert response.status_code == 400
    got = await call(dyn, "GetItem", TableName="dyn-broken", Key={"id": {"S": "ghost"}})
    assert "Item" not in got.json()


async def test_remove_takes_several_attributes(dyn: Aws) -> None:
    await seed(dyn)
    response = await sql(dyn, "UPDATE \"dyn-pq\" SET v = 'x' REMOVE n, missing WHERE id = 'b'")
    assert response.status_code == 200, response.text
    got = await call(dyn, "GetItem", TableName="dyn-pq", Key={"id": {"S": "b"}})
    assert got.json()["Item"] == {"id": {"S": "b"}, "v": {"S": "x"}}


async def test_update_cannot_change_a_key_attribute(dyn: Aws) -> None:
    await seed(dyn)
    response = await sql(dyn, "UPDATE \"dyn-pq\" SET id = 'other' WHERE id = 'a'")
    assert response.status_code == 400
    assert "part of the key" in response.json()["message"]
    removing = await sql(dyn, "UPDATE \"dyn-pq\" SET v = 'x' REMOVE id WHERE id = 'a'")
    assert removing.status_code == 400


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE \"dyn-pq\" SET v = 'x' WHERE v = 'apple'",
        "UPDATE \"dyn-pq\" SET v = 'x' WHERE id > 'a'",
        'DELETE FROM "dyn-pq" WHERE n = 1',
        "DELETE FROM \"dyn-pq\" WHERE id = 'a' AND n = 1",
    ],
)
async def test_update_and_delete_need_the_full_key(dyn: Aws, statement: str) -> None:
    await seed(dyn)
    response = await sql(dyn, statement)
    assert response.status_code == 400
    assert response.json()["__type"].endswith("ValidationException")


async def test_delete_removes_the_item(dyn: Aws) -> None:
    await seed(dyn)
    assert (await sql(dyn, "DELETE FROM \"dyn-pq\" WHERE id = 'b'")).status_code == 200
    assert await ids(dyn, 'SELECT * FROM "dyn-pq"') == ["a", "c"]


async def test_scan_pages_with_a_next_token(dyn: Aws) -> None:
    await seed(dyn)
    first = await sql(dyn, 'SELECT * FROM "dyn-pq"', Limit=2)
    body = first.json()
    assert len(body["Items"]) == 2
    assert "NextToken" in body
    second = await sql(dyn, 'SELECT * FROM "dyn-pq"', NextToken=body["NextToken"])
    assert [item["id"]["S"] for item in second.json()["Items"]] == ["c"]
    assert "NextToken" not in second.json()


async def test_a_bad_next_token_is_refused(dyn: Aws) -> None:
    await seed(dyn)
    response = await sql(dyn, 'SELECT * FROM "dyn-pq"', NextToken="not-a-token")
    assert response.status_code == 400
    assert "NextToken is not valid" in response.json()["message"]


async def test_consumed_capacity_is_reported_when_asked(dyn: Aws) -> None:
    await seed(dyn)
    response = await sql(dyn, "SELECT * FROM \"dyn-pq\" WHERE id = 'a'", ConsumedCapacity="TOTAL")
    assert response.json()["ConsumedCapacity"]["TableName"] == "dyn-pq"


async def test_a_statement_that_is_not_supported_is_refused(dyn: Aws) -> None:
    response = await sql(dyn, 'CREATE TABLE "dyn-x"')
    assert response.status_code == 400
    assert "not built on this server" in response.json()["message"]


@pytest.mark.parametrize(
    "statement",
    [
        'SELECT * FROM "dyn-pq" junk',
        "SELECT * FROM",
        "SELECT * FROM 'dyn-pq'",
        "SELECT * FROM \"dyn-pq\" WHERE id IN 'a'",
        'SELECT * FROM "dyn-pq" WHERE id = )',
        'SELECT * FROM "dyn-pq" WHERE id = @',
        'SELECT FROM "dyn-pq"',
        'SELECT * "dyn-pq"',
        "UPDATE \"dyn-pq\" v = 'x' WHERE id = 'a'",
        "UPDATE \"dyn-pq\" SET v 'x' WHERE id = 'a'",
        "UPDATE \"dyn-pq\" SET v = 'x' REMOVE",
        "DELETE \"dyn-pq\" WHERE id = 'a'",
        "DELETE FROM \"dyn-pq\" id = 'a'",
        "INSERT \"dyn-pq\" VALUE {'id': 'z'}",
        "INSERT INTO \"dyn-pq\" {'id': 'z'}",
        "INSERT INTO \"dyn-pq\" VALUE {id: 'z'}",
        "INSERT INTO \"dyn-pq\" VALUE {'id': 'z'",
        'SELECT * FROM "dyn-pq" WHERE id = \'a',
        'SELECT * FROM "dyn-pq" WHERE id = ?',
    ],
)
async def test_malformed_statements_are_refused(dyn: Aws, statement: str) -> None:
    await seed(dyn)
    response = await sql(dyn, statement)
    assert response.status_code == 400, statement
    assert response.json()["__type"].endswith("ValidationException")


async def test_an_unterminated_statement_is_refused(dyn: Aws) -> None:
    response = await sql(dyn, 'SELECT * FROM "dyn-pq" WHERE id =')
    assert response.status_code == 400


async def test_statements_with_a_trailing_semicolon_run(dyn: Aws) -> None:
    await seed(dyn)
    assert await ids(dyn, "SELECT * FROM \"dyn-pq\" WHERE id = 'a';") == ["a"]


async def test_parameters_must_match_the_placeholders(dyn: Aws) -> None:
    await seed(dyn)
    too_few = await sql(
        dyn, 'SELECT * FROM "dyn-pq" WHERE v = ? AND n = ?', Parameters=[{"S": "x"}]
    )
    assert too_few.status_code == 400
    too_many = await sql(dyn, "SELECT * FROM \"dyn-pq\" WHERE id = 'a'", Parameters=[{"S": "x"}])
    assert too_many.status_code == 400
    assert "Number of parameters" in too_many.json()["message"]


async def test_statement_length_is_checked_in_bytes(dyn: Aws) -> None:
    await seed(dyn)
    long_text = 'SELECT * FROM "dyn-pq" WHERE id = \'' + "\u20ac" * 3000 + "'"
    response = await sql(dyn, long_text)
    assert response.status_code == 400
    assert "Statement size" in response.json()["message"]


async def test_statement_length_limit_and_type(dyn: Aws) -> None:
    for bad in ("", "x" * 8193, None):
        response = await call(dyn, "ExecuteStatement", Statement=bad)
        assert response.status_code == 400, bad
        assert "Statement must be" in response.json()["message"]


async def test_deeply_nested_values_are_refused(dyn: Aws) -> None:
    await create(dyn, "dyn-deep")
    depth = 40
    value = "[" * depth + "1" + "]" * depth
    response = await sql(dyn, f"INSERT INTO \"dyn-deep\" VALUE {{'id': 'd', 'v': {value}}}")
    assert response.status_code == 400
    assert "nesting is too deep" in response.json()["message"]


async def test_a_struct_key_must_be_text(dyn: Aws) -> None:
    await create(dyn, "dyn-keys")
    response = await sql(dyn, "INSERT INTO \"dyn-keys\" VALUE {id: 'z'}")
    assert response.status_code == 400
    assert "struct keys are strings" in response.json()["message"]


async def test_a_name_in_a_table_position_must_be_a_name(dyn: Aws) -> None:
    response = await sql(dyn, "SELECT * FROM 'dyn-pq' WHERE id = 'a'")
    assert response.status_code == 400


async def test_table_names_from_another_prefix_are_denied(dyn: Aws) -> None:
    response = await sql(dyn, 'SELECT * FROM "other-ledger"')
    assert response.status_code == 400
    assert response.json()["__type"].endswith("AccessDeniedException")


async def test_batch_execute_answers_each_statement(dyn: Aws) -> None:
    await seed(dyn)
    response = await call(
        dyn,
        "BatchExecuteStatement",
        Statements=[
            {"Statement": 'SELECT * FROM "dyn-pq" WHERE id = ?', "Parameters": [{"S": "b"}]},
            {"Statement": "SELECT * FROM \"dyn-pq\" WHERE id = 'none'"},
            {"Statement": "SELECT * FROM \"dyn-missing\" WHERE id = 'a'"},
            {"Statement": "DELETE FROM \"dyn-pq\" WHERE v = 'x'"},
        ],
    )
    assert response.status_code == 200, response.text
    answers = response.json()["Responses"]
    assert answers[0]["Item"]["v"] == {"S": "banana"}
    assert answers[1] == {}
    assert answers[2]["Error"]["Code"] == "ResourceNotFoundException"
    assert answers[3]["Error"]["Code"] == "ValidationException"


async def test_batch_execute_needs_statements(dyn: Aws) -> None:
    missing = await call(dyn, "BatchExecuteStatement")
    assert missing.status_code == 400
    empty = await call(dyn, "BatchExecuteStatement", Statements=[])
    assert empty.status_code == 400
    no_text = await call(dyn, "BatchExecuteStatement", Statements=[{"Parameters": []}])
    assert no_text.status_code == 400
    not_a_dict = await call(dyn, "BatchExecuteStatement", Statements=["SELECT"])
    assert not_a_dict.status_code == 400


async def test_transaction_runs_every_statement(dyn: Aws) -> None:
    await seed(dyn)
    response = await call(
        dyn,
        "ExecuteTransaction",
        TransactStatements=[
            {"Statement": "UPDATE \"dyn-pq\" SET v = 'kiwi' WHERE id = 'a'"},
            {"Statement": "SELECT * FROM \"dyn-pq\" WHERE id = 'b'"},
            {"Statement": "INSERT INTO \"dyn-pq\" VALUE {'id': 'd', 'v': 'date'}"},
        ],
        ReturnConsumedCapacity="TOTAL",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["Responses"][1]["Item"]["v"] == {"S": "banana"}
    assert body["ConsumedCapacity"] == []
    assert await ids(dyn, 'SELECT * FROM "dyn-pq"') == ["a", "b", "c", "d"]


async def test_transaction_that_fails_changes_nothing(dyn: Aws) -> None:
    await seed(dyn)
    response = await call(
        dyn,
        "ExecuteTransaction",
        TransactStatements=[
            {"Statement": "UPDATE \"dyn-pq\" SET v = 'kiwi' WHERE id = 'a'"},
            {"Statement": "INSERT INTO \"dyn-pq\" VALUE {'id': 'a', 'v': 'twice'}"},
        ],
    )
    assert response.status_code == 400
    body = response.json()
    assert body["__type"].endswith("TransactionCanceledException")
    reasons = body["CancellationReasons"]
    assert reasons[0] == {"Code": "None"}
    assert reasons[1]["Code"] == "DuplicateItemException"
    got = await call(dyn, "GetItem", TableName="dyn-pq", Key={"id": {"S": "a"}})
    assert got.json()["Item"]["v"] == {"S": "apple"}


async def test_transaction_needs_well_formed_entries(dyn: Aws) -> None:
    missing = await call(dyn, "ExecuteTransaction")
    assert missing.status_code == 400
    bad_entry = await call(dyn, "ExecuteTransaction", TransactStatements=[{"Statement": 1}])
    assert bad_entry.status_code == 400


async def test_transaction_repeats_the_answer_for_the_same_token(dyn: Aws) -> None:
    await seed(dyn)
    body: dict[str, Any] = {
        "TransactStatements": [{"Statement": "SELECT * FROM \"dyn-pq\" WHERE id = 'a'"}],
        "ClientRequestToken": "same-token-1",
    }
    first = await call(dyn, "ExecuteTransaction", **body)
    second = await call(dyn, "ExecuteTransaction", **body)
    assert first.status_code == 200
    assert second.json() == first.json()
