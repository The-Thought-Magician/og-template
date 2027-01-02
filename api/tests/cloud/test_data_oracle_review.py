"""Checks for the faults fixed in the Oracle NoSQL data files: the statement reader, the value
checks, the rules of rows and tables, the paged lists, and the key's table prefix.

The unit tests need no database. The calls at the bottom go through the same HTTP door as the
other Oracle tests, against Postgres, and are signed as the cloud's signature asks.
"""

import asyncio
import json
from datetime import UTC, datetime
from typing import Any, cast
from urllib.parse import quote

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.data import (
    oracle,
    tables_oracle,  # noqa: F401  (registers the tables on the shared Base)
)
from app.cloud.data import oracle_query as query
from app.cloud.data import oracle_shape as shape
from app.cloud.data import oracle_tables as tables
from app.cloud.data.oracle_borneo_codes import BorneoError, token_text
from app.cloud.data.oracle_borneo_rows import _ttl
from app.cloud.data.oracle_parse import parse
from app.cloud.data.oracle_sql import AlterTable, CreateTable, Select, SqlError, TypeSpec
from app.cloud.data.settings_oracle import NosqlSettings
from app.cloud.data.tables_oracle import NosqlTable

from .secrets_support import body_digest, http_date, oci_signature, rsa_pair, store_key
from .test_data_oracle_borneo import (  # noqa: F401  (the fixture and its helpers)
    COMPARTMENT,
    KEY,
    LIMITED,
    Borneo,
    Refusal,
    borneo,
    make_users,
    refused,
)


def select(text: str) -> Select:
    statement = parse(text)
    assert isinstance(statement, Select)
    return statement


def create_table(text: str) -> CreateTable:
    statement = parse(text)
    assert isinstance(statement, CreateTable)
    return statement


def alter_table(text: str) -> AlterTable:
    statement = parse(text)
    assert isinstance(statement, AlterTable)
    return statement


def _column(name: str, kind: str, nullable: bool = True) -> dict[str, Any]:
    return {
        "name": name,
        "type": kind,
        "isNullable": nullable,
        "hasDefault": False,
        "default": None,
    }


def _table(columns: list[dict[str, Any]], primary: list[str]) -> NosqlTable:
    return NosqlTable(
        id="ocid1.nosqltable.oc1..review",
        compartment_id="review",
        name="t",
        ddl="",
        schema={"columns": columns, "primary": primary, "shard": [], "ttl_days": None},
        limits={},
        freeform_tags={},
        defined_tags={},
    )


SCHEMA_TABLE = _table([_column("id", "INTEGER", False), _column("n", "STRING")], ["id"])


# Unit checks: the statement reader.


def test_a_statement_with_a_lone_surrogate_or_a_nul_is_refused() -> None:
    with pytest.raises(SqlError):
        parse("SELECT * FROM t WHERE n = '\ud800'")
    with pytest.raises(SqlError):
        parse("SELECT * FROM t WHERE n = 'a\x00'")


def test_a_whole_number_longer_than_python_reads_is_refused_in_a_sentence() -> None:
    with pytest.raises(SqlError, match="too long"):
        parse("SELECT * FROM t LIMIT " + "9" * 5000)
    with pytest.raises(SqlError, match="too long"):
        parse("SELECT * FROM t WHERE n = " + "9" * 5000)


def test_many_minus_signs_in_a_row_are_refused_without_recursing() -> None:
    with pytest.raises(SqlError, match="only for numbers"):
        parse("SELECT * FROM t WHERE n = " + "- " * 3000 + "1")


def test_a_single_minus_sign_still_reads_a_negative_number() -> None:
    statement = select("SELECT * FROM t WHERE id > -5")
    assert statement.where.right.value == -5


def test_a_long_run_of_not_is_refused_and_a_short_one_is_read() -> None:
    assert select("SELECT * FROM t WHERE NOT NOT NOT n = 1").where is not None
    with pytest.raises(SqlError, match="nested too deeply"):
        parse("SELECT * FROM t WHERE " + "NOT " * 500 + "n = 1")


# Unit checks: the table rules that can be read without a database.


def test_a_key_column_is_never_null_whatever_the_ddl_says() -> None:
    schema = tables._schema(create_table("CREATE TABLE t (id INTEGER, n STRING, PRIMARY KEY (id))"))
    assert schema["columns"][0]["isNullable"] is False
    assert schema["columns"][1]["isNullable"] is True


def test_a_default_of_the_wrong_type_is_refused() -> None:
    with pytest.raises(Refused):
        tables._schema(
            create_table("CREATE TABLE t (id INTEGER, n INTEGER DEFAULT 'x', PRIMARY KEY (id))")
        )


def test_a_time_to_live_past_the_limit_is_refused() -> None:
    with pytest.raises(Refused):
        tables._schema(
            create_table("CREATE TABLE t (id INTEGER, PRIMARY KEY (id)) USING TTL 99999999 DAYS")
        )


def test_a_column_under_an_index_cannot_be_dropped() -> None:
    table = _table([_column("id", "INTEGER", False), _column("n", "STRING")], ["id"])
    statement = alter_table("ALTER TABLE t (DROP n)")
    with pytest.raises(Refused):
        tables._alter(table, statement, {"n"})
    tables._alter(table, statement, set())
    assert [c["name"] for c in table.schema["columns"]] == ["id"]


def test_an_added_column_with_a_bad_default_is_refused() -> None:
    table = _table([_column("id", "INTEGER", False)], ["id"])
    with pytest.raises(Refused):
        tables._alter(table, alter_table("ALTER TABLE t (ADD m INTEGER DEFAULT 'x')"), set())


# Unit checks: the value shapes.


def test_a_number_that_is_not_finite_is_refused() -> None:
    for value in (10**400, float("nan"), float("inf")):
        with pytest.raises(Refused):
            shape.check_value(TypeSpec("DOUBLE"), value)
    assert shape.check_value(TypeSpec("NUMBER"), 5) == 5.0


def test_text_that_postgres_cannot_keep_is_refused() -> None:
    for value in ("a\x00b", "\ud800"):
        with pytest.raises(Refused):
            shape.check_value(TypeSpec("STRING"), value)
    with pytest.raises(Refused):
        shape.text_of({"name": "a\x00"}, "name")


def test_a_json_value_holds_only_what_postgres_keeps() -> None:
    value = {"a": [1, "x", None]}
    assert shape.check_value(TypeSpec("JSON"), value) == value
    for bad in ({"a": ["b\x00"]}, {"k\x00": 1}, [float("nan")], {"a": {"b": float("inf")}}):
        with pytest.raises(Refused):
            shape.check_value(TypeSpec("JSON"), bad)


def test_tags_are_text_and_defined_tags_are_grouped() -> None:
    assert shape.tags_of({"a": "b"}, defined=False) == {"a": "b"}
    assert shape.tags_of({"ns": {"k": 1}}, defined=True) == {"ns": {"k": 1}}
    assert shape.tags_of(None, defined=False) == {}
    for bad, defined in (({"a": 1}, False), (["x"], False), ({"ns": "v"}, True)):
        with pytest.raises(Refused):
            shape.tags_of(bad, defined=defined)


def test_a_body_nested_too_deep_to_read_is_refused_not_crashed() -> None:
    with pytest.raises(Refused):
        shape.body_of(b"[" * 100_000 + b"]" * 100_000)


def test_a_body_that_is_not_json_is_refused_in_words() -> None:
    with pytest.raises(Refused, match="not valid JSON"):
        shape.body_of(b'{"name": ')


def test_a_bound_value_of_the_wrong_type_is_refused_before_the_scan() -> None:
    statement = select("SELECT * FROM t WHERE id > $x")
    with pytest.raises(Refused):
        query.check_select(SCHEMA_TABLE, statement, {"x": "abc"})
    assert query.check_select(SCHEMA_TABLE, statement, {"x": 5})


def test_variables_must_be_a_json_object() -> None:
    with pytest.raises(Refused):
        query.parse_query("SELECT * FROM t", cast(dict[str, Any], ["x"]))  # a list, on purpose


async def test_a_query_past_its_time_limit_is_a_refusal() -> None:
    class Slow:
        async def stream_scalars(self, statement: Any) -> None:
            await asyncio.sleep(10)

    with pytest.raises(Refused) as caught:
        await query.run(
            cast(AsyncSession, Slow()), SCHEMA_TABLE, select("SELECT * FROM t"), {}, "s" * 32,
            NosqlSettings(),
            datetime.now(UTC), None, 10, 1 << 20, 0.01, "d",
        )  # fmt: skip
    assert caught.value.code == "RequestTimeout"


def test_a_borneo_time_to_live_is_a_count_of_days() -> None:
    assert _ttl("5 DAYS") == 5
    assert _ttl(None) is None
    for bad in ("9" * 30 + " DAYS", "\u0663 DAYS", "5 WEEKS"):
        with pytest.raises(BorneoError):
            _ttl(bad)


def test_a_continuation_key_that_is_not_text_is_refused() -> None:
    assert token_text(b"abc") == "abc"
    with pytest.raises(BorneoError):
        token_text(b"\xff\xfe")


def test_a_limit_must_be_ascii_digits() -> None:
    assert oracle._limit({"limit": "5"}, 10) == 5
    with pytest.raises(Refused):
        oracle._limit({"limit": "\u00b2"}, 10)


# Database checks through the HTTP door. The JSON calls are signed with the key they name.


async def send(
    api: Borneo, key: str, private: Any, method: str, target: str, body: Any = None
) -> httpx.Response:
    raw = b"" if body is None else json.dumps(body).encode()
    names = ["(request-target)", "host", "date"]
    values = {"(request-target)": f"{method.lower()} {target}", "host": "test"}
    values["date"] = http_date(datetime.now(UTC))
    headers: dict[str, str] = {}
    if method in ("POST", "PUT"):
        names += ["content-length", "content-type", "x-content-sha256"]
        values |= {
            "content-length": str(len(raw)),
            "content-type": "application/json",
            "x-content-sha256": body_digest(raw),
        }
        headers["content-type"] = "application/json"
    lines = [(name, values[name]) for name in names]
    params = (
        f'version="1",keyId="{key}",algorithm="rsa-sha256",headers="{" ".join(names)}",'
        f'signature="{oci_signature(private, lines)}"'
    )
    headers |= {name: values[name] for name in names[1:]}
    headers["authorization"] = f"Signature {params}"
    return await api.http.request(method, target, content=raw, headers=headers)


async def test_two_writers_making_one_table_at_once_only_one_succeeds(borneo: Borneo) -> None:
    ddl = {"st": "CREATE TABLE race (id INTEGER, PRIMARY KEY (id))"}
    results = await asyncio.gather(
        borneo.op(15, payload=ddl), borneo.op(15, payload=ddl), return_exceptions=True
    )
    won = [r for r in results if isinstance(r, dict)]
    lost = [r for r in results if isinstance(r, Refusal)]
    assert len(won) == 1 and len(lost) == 1
    assert lost[0].number == 9


async def test_a_list_of_tables_pages_and_a_page_size_out_of_range_is_refused(
    borneo: Borneo,
) -> None:
    for name in ("alpha", "beta", "gamma"):
        await borneo.op(15, payload={"st": f"CREATE TABLE {name} (id INTEGER, PRIMARY KEY (id))"})
    first = await borneo.op(14, payload={"ls": 0, "lx": 2})
    assert first["tb"] == ["alpha", "beta"] and first["li"] == 1
    second = await borneo.op(14, payload={"ls": 2, "lx": 2})
    assert second["tb"] == ["gamma"]
    assert (await refused(borneo.op(14, payload={"ls": 0, "lx": 5000}))).number == 4


async def test_a_json_list_of_tables_pages_with_its_token(borneo: Borneo) -> None:
    for name in ("alpha", "beta", "gamma"):
        await borneo.op(15, payload={"st": f"CREATE TABLE {name} (id INTEGER, PRIMARY KEY (id))"})
    path = f"/20190828/tables?compartmentId={COMPARTMENT}&limit=2"
    first = await send(borneo, KEY, borneo.private, "GET", path)
    assert first.status_code == 200
    assert [t["name"] for t in first.json()["items"]] == ["alpha", "beta"]
    token = quote(first.headers["opc-next-page"], safe="")
    second = await send(borneo, KEY, borneo.private, "GET", f"{path}&page={token}")
    assert [t["name"] for t in second.json()["items"]] == ["gamma"]
    assert "opc-next-page" not in second.headers


async def test_a_json_list_of_work_requests_pages(borneo: Borneo) -> None:
    for name in ("alpha", "beta", "gamma"):
        await borneo.op(15, payload={"st": f"CREATE TABLE {name} (id INTEGER, PRIMARY KEY (id))"})
    path = f"/20190828/workRequests?compartmentId={COMPARTMENT}&limit=2"
    first = await send(borneo, KEY, borneo.private, "GET", path)
    assert len(first.json()["items"]) == 2
    token = quote(first.headers["opc-next-page"], safe="")
    second = await send(borneo, KEY, borneo.private, "GET", f"{path}&page={token}")
    assert len(second.json()["items"]) == 1


async def test_a_key_sees_no_work_of_tables_outside_its_prefix(cloud: Any, borneo: Borneo) -> None:
    private, public = rsa_pair()
    await store_key(
        cloud, id=LIMITED, cloud="oracle", public_key=public, queue_prefix="", group_prefix="",
        settings={"table_prefix": "mine_"},
    )  # fmt: skip
    await borneo.op(15, payload={"st": "CREATE TABLE other_a (id INTEGER, PRIMARY KEY (id))"})
    made = await send(
        borneo, LIMITED, private, "POST", "/20190828/tables",
        {"name": "mine_b", "compartmentId": COMPARTMENT,
         "ddlStatement": "CREATE TABLE mine_b (id INTEGER, PRIMARY KEY (id))"},
    )  # fmt: skip
    assert made.status_code == 200
    path = f"/20190828/workRequests?compartmentId={COMPARTMENT}"
    seen = (await send(borneo, LIMITED, private, "GET", path)).json()["items"]
    assert len(seen) == 1
    everything = (await send(borneo, KEY, borneo.private, "GET", path)).json()["items"]
    assert len(everything) == 2
    table_id = (await borneo.op(11, "other_a"))["to"]
    hidden = next(w for w in everything if w["resources"][0]["identifier"] == table_id)
    gone = await send(borneo, LIMITED, private, "GET", f"/20190828/workRequests/{hidden['id']}")
    assert gone.status_code == 404


async def test_an_alter_keeps_the_tags_the_table_has(borneo: Borneo) -> None:
    await borneo.op(
        15,
        payload={"st": "CREATE TABLE tagged (id INTEGER, PRIMARY KEY (id))", "ff": '{"team": "a"}'},
    )
    await borneo.op(15, payload={"st": "ALTER TABLE tagged (ADD note STRING)"})
    got = await borneo.op(11, "tagged")
    assert json.loads(got["ff"]) == {"team": "a"}


async def test_a_multi_delete_token_that_is_not_text_is_refused(borneo: Borneo) -> None:
    await borneo.op(
        15,
        payload={"st": "CREATE TABLE logs (k STRING, seq INTEGER, PRIMARY KEY (SHARD (k), seq))"},
    )
    failure = await refused(borneo.op(10, "logs", {"k": {"k": "a"}, "ck": b"\xff"}))
    assert failure.number == 4


async def test_an_index_key_that_is_not_a_column_name_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    path = f"/20190828/tables/users/indexes?compartmentId={COMPARTMENT}"
    body = {"name": "ix", "compartmentId": COMPARTMENT, "keys": [{"columnName": ["id"]}]}
    response = await send(borneo, KEY, borneo.private, "POST", path, body)
    assert response.status_code == 400


async def test_an_index_on_a_column_blocks_its_drop(borneo: Borneo) -> None:
    await make_users(borneo)
    await borneo.op(15, payload={"st": "CREATE INDEX byname ON users (name)"})
    failure = await refused(borneo.op(15, payload={"st": "ALTER TABLE users (DROP name)"}))
    assert failure.number == 4


async def test_a_json_query_with_a_bad_bound_value_or_timeout_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    path = "/20190828/query"
    bad_value = {"statement": "SELECT * FROM users WHERE id > $x", "compartmentId": COMPARTMENT,
                 "variables": {"x": "abc"}}  # fmt: skip
    slow = {"statement": "SELECT * FROM users", "compartmentId": COMPARTMENT, "timeoutInMs": "soon"}
    assert (await send(borneo, KEY, borneo.private, "POST", path, bad_value)).status_code == 400
    assert (await send(borneo, KEY, borneo.private, "POST", path, slow)).status_code == 400


async def test_a_prepared_plan_of_a_bad_statement_is_refused_not_crashed(borneo: Borneo) -> None:
    response = await send(
        borneo, KEY, borneo.private, "GET",
        "/20190828/query/prepare?statement=" + quote("SELECT FROM", safe=""),
    )  # fmt: skip
    assert response.status_code == 400


async def test_a_json_table_with_bad_tags_is_refused(borneo: Borneo) -> None:
    body = {"name": "bad", "compartmentId": COMPARTMENT,
            "ddlStatement": "CREATE TABLE bad (id INTEGER, PRIMARY KEY (id))",
            "freeformTags": {"a": 1}}  # fmt: skip
    response = await send(borneo, KEY, borneo.private, "POST", "/20190828/tables", body)
    assert response.status_code == 400
