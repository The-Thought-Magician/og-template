"""Bigtable's SQL calls through the HTTP door on Postgres: PrepareQuery and ExecuteQuery over a
table,
with WHERE, parameters, LIMIT, as_of, resume tokens, the proto batches and their checksums, and
every
refusal (history, ORDER BY, functions, a bad prefix, an expired or foreign prepared query)."""

import base64
import json
from typing import Any

from app.cloud.data.google_sql_wire import crc32c

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401

PROJECT = "projects/p"
INSTANCE = f"{PROJECT}/instances/instance-1"
TABLE = f"{INSTANCE}/tables/t1"
BASE = "/v2"
STRING_TYPE = {"stringType": {"encoding": {"utf8Bytes": {}}}}


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def read_varint(data: bytes, pos: int) -> tuple[int, int]:
    number, shift = 0, 0
    while True:
        byte = data[pos]
        number |= (byte & 0x7F) << shift
        pos += 1
        shift += 7
        if not byte & 0x80:
            return number, pos


def fields(data: bytes) -> list[tuple[int, int, Any]]:
    """The (field number, wire type, payload) of each field of a message."""
    out: list[tuple[int, int, Any]] = []
    pos = 0
    while pos < len(data):
        tag, pos = read_varint(data, pos)
        number, wire = tag >> 3, tag & 7
        if wire == 2:
            length, pos = read_varint(data, pos)
            out.append((number, wire, data[pos : pos + length]))
            pos += length
        else:
            value, pos = read_varint(data, pos)
            out.append((number, wire, value))
    return out


def decode_value(data: bytes) -> Any:
    """One Value message as Python: bytes, str, int, bool, or None for an empty value."""
    if not data:
        return None
    number, wire, payload = fields(data)[0]
    if number == 2:
        return payload
    if number == 3:
        return payload.decode()
    if number == 6:
        return payload - 2**64 if payload >= 2**63 else payload
    if number == 10:
        return bool(payload)
    return payload


def rows_of(messages: list[dict[str, Any]]) -> list[list[Any]]:
    """The rows of an ExecuteQuery answer, with each batch's checksum checked on the way."""
    return batch_rows(messages[1:], len(messages[0]["metadata"]["protoSchema"]["columns"]))


def batch_rows(messages: list[dict[str, Any]], columns: int) -> list[list[Any]]:
    values: list[Any] = []
    for message in messages:
        result = message["results"]
        data = base64.b64decode(result["protoRowsBatch"]["batchData"])
        assert crc32c(data) == result["batchChecksum"]
        values.extend(decode_value(payload) for number, _, payload in fields(data) if number == 2)
    return [values[i : i + columns] for i in range(0, len(values), columns)]


async def make_world(google: Google) -> None:
    """An instance, a table t1 with family cf, and three rows: r1 and r2 with q, r3 with only
    other."""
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
            "tableId": "t1",
            "table": {"columnFamilies": {"cf": {}}},
        },
    )
    cells = [
        ("r1", "q", "v1", "1000"),
        ("r2", "q", "v2", "2000"),
        ("r3", "other", "x", "1000"),
    ]
    for row, qualifier, value, ts in cells:
        await google.ok(
            "POST",
            f"{BASE}/{TABLE}:mutateRow",
            {
                "rowKey": b64(row),
                "mutations": [
                    {
                        "setCell": {
                            "familyName": "cf",
                            "columnQualifier": b64(qualifier),
                            "timestampMicros": ts,
                            "value": b64(value),
                        }
                    }
                ],
            },
        )


async def run_query(
    google: Google, query: str, params: dict[str, Any] | None = None
) -> list[list[Any]]:
    messages = await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}:executeQuery",
        {
            "query": query,
            "params": params or {},
        },
    )
    return rows_of(messages)


async def test_key_and_cell_come_back_as_rows(google: Google) -> None:
    await make_world(google)
    rows = await run_query(google, "SELECT _key, cf['q'] AS v FROM t1")
    assert rows == [[b"r1", b"v1"], [b"r2", b"v2"], [b"r3", None]]


async def test_where_filters_rows(google: Google) -> None:
    await make_world(google)
    assert await run_query(google, "SELECT _key FROM t1 WHERE cf['q'] = 'v2'") == [[b"r2"]]


async def test_is_null_and_is_not_null(google: Google) -> None:
    await make_world(google)
    assert await run_query(google, "SELECT _key FROM t1 WHERE cf['q'] IS NULL") == [[b"r3"]]
    not_null = await run_query(google, "SELECT _key FROM t1 WHERE cf['q'] IS NOT NULL")
    assert not_null == [[b"r1"], [b"r2"]]


async def test_or_and_limit(google: Google) -> None:
    await make_world(google)
    query = "SELECT _key FROM t1 WHERE cf['q'] = 'v1' OR cf['q'] = 'v2' LIMIT 1"
    assert await run_query(google, query) == [[b"r1"]]
    assert await run_query(google, "SELECT _key FROM t1 LIMIT 0") == []


async def test_as_of_shows_the_cells_of_that_time(google: Google) -> None:
    await make_world(google)
    query = (
        "SELECT cf['q'] AS v FROM t1(as_of => TIMESTAMP('1970-01-01T00:00:00.001500Z')) "
        "WHERE cf['q'] IS NOT NULL"
    )
    assert await run_query(google, query) == [[b"v1"]]


async def test_a_prepared_query_takes_a_typed_parameter(google: Google) -> None:
    await make_world(google)
    prepared = await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}:prepareQuery",
        {
            "query": "SELECT _key, cf['q'] AS v FROM t1 WHERE _key = @k",
            "paramTypes": {"k": STRING_TYPE},
        },
    )
    names = [column["name"] for column in prepared["metadata"]["protoSchema"]["columns"]]
    assert names == ["_key", "v"]
    assert "bytesType" in prepared["metadata"]["protoSchema"]["columns"][0]["type"]
    assert prepared["validUntil"].endswith("Z")
    messages = await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}:executeQuery",
        {
            "preparedQuery": prepared["preparedQuery"],
            "params": {"k": {"stringValue": "r2"}},
        },
    )
    # The client has the metadata from PrepareQuery, and refuses a second copy.
    assert not any("metadata" in message for message in messages)
    assert batch_rows(messages, len(names)) == [[b"r2", b"v2"]]


async def test_a_row_limit_is_a_refusal_not_a_cut(google: Google, monkeypatch: Any) -> None:
    await make_world(google)
    monkeypatch.setenv("GOOGLE_SQL_ROW_LIMIT", "1")
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}:executeQuery",
        {
            "query": "SELECT _key FROM t1",
            "params": {},
        },
    )
    assert status == "RESOURCE_EXHAUSTED"


async def test_a_resume_token_skips_the_rows_it_covers(google: Google) -> None:
    await make_world(google)
    messages = await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}:executeQuery",
        {
            "query": "SELECT _key FROM t1",
            "params": {},
        },
    )
    token = messages[1]["results"]["resumeToken"]
    assert token
    after = await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}:executeQuery",
        {
            "query": "SELECT _key FROM t1",
            "params": {},
            "resumeToken": token,
        },
    )
    assert rows_of(after) == []


async def test_refused_constructs_are_named_not_run(google: Google) -> None:
    await make_world(google)
    refused = [
        "SELECT * FROM t1",
        "SELECT _key FROM t1 ORDER BY _key",
        "SELECT _key FROM t1 GROUP BY _key",
        "SELECT _key FROM t1 JOIN t1 ON _key = _key",
        "SELECT _key FROM t1 UNION ALL SELECT _key FROM t1",
        "SELECT cf['q'] FROM t1(with_history => TRUE)",
        "SELECT cf['q'] FROM t1(latest_n => 2)",
        "SELECT LENGTH(cf['q']) FROM t1",
        "SELECT _key FROM t1 WHERE cf['q'] = 'v' + 'x'",
        "SELECT CAST(cf['q'] AS INT64) FROM t1",
    ]
    for query in refused:
        status = await google.refused(
            "POST",
            f"{BASE}/{INSTANCE}:executeQuery",
            {
                "query": query,
                "params": {},
            },
        )
        assert status == "UNIMPLEMENTED", query


async def test_text_that_is_not_a_select_is_invalid(google: Google) -> None:
    await make_world(google)
    for query in [
        "DELETE FROM t1",
        "SELECT FROM t1",
        "SELECT cf FROM t1",
        "SELECT _key FROM t1(as_of => 5)",
    ]:
        status = await google.refused(
            "POST",
            f"{BASE}/{INSTANCE}:executeQuery",
            {
                "query": query,
                "params": {},
            },
        )
        assert status == "INVALID_ARGUMENT", query


async def test_a_missing_table_is_not_found(google: Google) -> None:
    await make_world(google)
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}:executeQuery",
        {
            "query": "SELECT _key FROM nope",
            "params": {},
        },
    )
    assert status == "NOT_FOUND"


async def test_an_expired_prepared_query_is_refused(google: Google) -> None:
    await make_world(google)
    body = {"i": INSTANCE, "q": "SELECT _key FROM t1", "t": {}, "v": 0}
    token = b"BTQ1:" + base64.b64encode(json.dumps(body).encode())
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}:executeQuery",
        {
            "preparedQuery": base64.b64encode(token).decode(),
            "params": {},
        },
    )
    assert status == "FAILED_PRECONDITION"


async def test_a_prepared_query_of_another_instance_is_refused(google: Google) -> None:
    await make_world(google)
    body = {"i": f"{PROJECT}/instances/other", "q": "SELECT _key FROM t1", "t": {}, "v": 2**62}
    token = b"BTQ1:" + base64.b64encode(json.dumps(body).encode())
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}:executeQuery",
        {
            "preparedQuery": base64.b64encode(token).decode(),
            "params": {},
        },
    )
    assert status == "INVALID_ARGUMENT"


async def test_a_parameter_of_the_wrong_type_is_refused(google: Google) -> None:
    await make_world(google)
    prepared = await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}:prepareQuery",
        {
            "query": "SELECT _key FROM t1 WHERE _key = @k",
            "paramTypes": {"k": STRING_TYPE},
        },
    )
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}:executeQuery",
        {
            "preparedQuery": prepared["preparedQuery"],
            "params": {"k": {"intValue": "3"}},
        },
    )
    assert status == "INVALID_ARGUMENT"


async def test_an_undeclared_parameter_is_refused(google: Google) -> None:
    await make_world(google)
    prepared = await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}:prepareQuery",
        {
            "query": "SELECT _key FROM t1",
            "paramTypes": {},
        },
    )
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}:executeQuery",
        {
            "preparedQuery": prepared["preparedQuery"],
            "params": {"x": {"stringValue": "r1"}},
        },
    )
    assert status == "INVALID_ARGUMENT"


async def test_a_parameter_without_a_value_is_refused(google: Google) -> None:
    await make_world(google)
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}:executeQuery",
        {
            "query": "SELECT _key FROM t1 WHERE _key = @k",
            "params": {},
        },
    )
    assert status == "INVALID_ARGUMENT"


async def test_a_key_outside_its_prefix_cannot_read_a_table(
    google: Google, limited_google: Google
) -> None:
    await make_world(google)
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/tables",
        {
            "tableId": "app-x",
            "table": {"columnFamilies": {"cf": {}}},
        },
    )
    status = await limited_google.refused(
        "POST",
        f"{BASE}/{INSTANCE}:executeQuery",
        {
            "query": "SELECT _key FROM t1",
            "params": {},
        },
    )
    assert status == "PERMISSION_DENIED"
    allowed = await limited_google.ok(
        "POST",
        f"{BASE}/{INSTANCE}:executeQuery",
        {
            "query": "SELECT _key FROM `app-x`",
            "params": {},
        },
    )
    assert rows_of(allowed) == []


async def test_a_column_of_a_view_keeps_its_name_without_as(google: Google) -> None:
    await make_world(google)
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/logicalViews",
        {"query": "SELECT _key AS k, cf['q'] AS v FROM t1"},
        "logicalViewId=named",
    )
    messages = await google.ok(
        "POST", f"{BASE}/{INSTANCE}:executeQuery", {"query": "SELECT k, v FROM named", "params": {}}
    )
    columns = messages[0]["metadata"]["protoSchema"]["columns"]
    assert [column["name"] for column in columns] == ["k", "v"]
