"""Bigtable's SQL refusals through the HTTP door, on Postgres: a prepared query token that is not
one this server gave, a resume token that is not usable, a logical view that cannot be read as of a
time or resumed, and query clauses whose values have the wrong type or are out of range."""

import base64
import json
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused, Request
from app.cloud.data import google_bt_sql
from app.cloud.data import google_sql_eval as ev
from app.cloud.data import google_sql_wire as wire
from app.cloud.data.google_bt_sql import Plan
from app.cloud.data.google_sql_parse import parse
from app.cloud.data.settings_google import load as load_settings
from app.config import Settings

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_sql import (
    BASE,
    INSTANCE,
    STRING_TYPE,
    TABLE,
    batch_rows,
    make_world,
    rows_of,
)

QUERY = f"{BASE}/{INSTANCE}:executeQuery"


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


async def make_view(google: Google) -> None:
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/logicalViews",
        {"query": "SELECT _key AS k FROM t1"},
        "logicalViewId=lv1",
    )


@pytest.mark.parametrize(
    "token",
    [
        "!!!",
        b64(b"no prefix here"),
        b64(b"BTQ1:" + b"not base64 json!"),
        b64(b"BTQ1:" + b64(json.dumps([1]).encode()).encode()),
    ],
)
async def test_a_prepared_query_token_this_server_did_not_give_is_refused(
    google: Google, token: str
) -> None:
    await make_world(google)
    body = {"preparedQuery": token, "params": {}}
    assert await google.refused("POST", QUERY, body) == "INVALID_ARGUMENT"


@pytest.mark.parametrize(
    "token, status",
    [
        ("!!!", "INVALID_ARGUMENT"),
        (b64(b"garbage"), "INVALID_ARGUMENT"),
        (b64(b"end"), "UNIMPLEMENTED"),
    ],
)
async def test_a_resume_token_that_is_not_usable_here_is_refused(
    google: Google, token: str, status: str
) -> None:
    await make_world(google)
    body = {"query": "SELECT _key FROM t1", "params": {}, "resumeToken": token}
    assert await google.refused("POST", QUERY, body) == status


async def test_a_logical_view_cannot_be_read_as_of_a_time_or_resumed(google: Google) -> None:
    await make_world(google)
    await make_view(google)
    as_of = "SELECT k FROM lv1(as_of => TIMESTAMP('2000-01-01T00:00:00Z'))"
    body = {"query": as_of, "params": {}}
    assert await google.refused("POST", QUERY, body) == "INVALID_ARGUMENT"
    resumed = {"query": "SELECT k FROM lv1", "params": {}, "resumeToken": b64(b"x")}
    assert await google.refused("POST", QUERY, resumed) == "UNIMPLEMENTED"


async def test_two_columns_with_one_name_are_refused(google: Google) -> None:
    await make_world(google)
    query = "SELECT _key AS x, cf['q'] AS x FROM t1"
    assert await google.refused("POST", QUERY, {"query": query, "params": {}}) == (
        "INVALID_ARGUMENT"
    )


async def test_a_limit_is_a_whole_number_of_rows(google: Google) -> None:
    await make_world(google)
    text_limit = {"query": "SELECT _key FROM t1 LIMIT 'two'", "params": {}}
    assert await google.refused("POST", QUERY, text_limit) == "INVALID_ARGUMENT"
    negative = {"query": "SELECT _key FROM t1 LIMIT @n", "params": {"n": {"intValue": "-1"}}}
    assert await google.refused("POST", QUERY, negative) == "INVALID_ARGUMENT"


async def test_as_of_is_a_timestamp(google: Google) -> None:
    await make_world(google)
    body = {"query": "SELECT _key FROM t1(as_of => 'yesterday')", "params": {}}
    assert await google.refused("POST", QUERY, body) == "INVALID_ARGUMENT"


async def test_a_parameter_the_query_uses_must_have_a_value(google: Google) -> None:
    await make_world(google)
    body = {"query": "SELECT _key FROM t1 WHERE _key = @k", "params": {}}
    assert await google.refused("POST", QUERY, body) == "INVALID_ARGUMENT"


async def test_as_of_takes_a_timestamp_and_not_a_number(google: Google) -> None:
    await make_world(google)
    body = {
        "query": "SELECT _key FROM t1(as_of => @t)",
        "params": {"t": {"intValue": "5"}},
    }
    assert await google.refused("POST", QUERY, body) == "INVALID_ARGUMENT"


async def test_an_unnamed_cell_column_is_named_by_its_family_and_qualifier(google: Google) -> None:
    await make_world(google)
    messages = await google.ok("POST", QUERY, {"query": "SELECT cf['q'] FROM t1", "params": {}})
    names = [column["name"] for column in messages[0]["metadata"]["protoSchema"]["columns"]]
    assert names == ["cf.q"]


async def test_a_scan_over_the_limit_is_refused_as_exhausted(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_world(google)
    real = load_settings()
    small = real.model_copy(update={"google_data_scan_limit": 1})
    monkeypatch.setattr(google_bt_sql, "load_settings", lambda: small)
    body = {"query": "SELECT _key FROM t1", "params": {}}
    assert await google.refused("POST", QUERY, body) == "RESOURCE_EXHAUSTED"


async def test_the_newest_of_several_versions_of_a_cell_is_the_one_read(google: Google) -> None:
    await make_world(google)
    newer = {
        "rowKey": b64(b"r1"),
        "mutations": [
            {
                "setCell": {
                    "familyName": "cf",
                    "columnQualifier": b64(b"q"),
                    "timestampMicros": "3000",
                    "value": b64(b"v-new"),
                }
            }
        ],
    }
    await google.ok("POST", f"{BASE}/{TABLE}:mutateRow", newer)
    messages = await google.ok(
        "POST", QUERY, {"query": "SELECT _key, cf['q'] FROM t1", "params": {}}
    )
    assert [b"r1", b"v-new"] in rows_of(messages)


async def test_a_prepared_parameter_with_no_value_in_the_call_is_refused(google: Google) -> None:
    await make_world(google)
    prepared = await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}:prepareQuery",
        {"query": "SELECT _key FROM t1 WHERE _key = @k", "paramTypes": {"k": STRING_TYPE}},
    )
    body = {"preparedQuery": prepared["preparedQuery"], "params": {}}
    assert await google.refused("POST", QUERY, body) == "INVALID_ARGUMENT"


async def test_a_null_as_of_parameter_is_refused_as_not_a_timestamp(google: Google) -> None:
    await make_world(google)
    prepared = await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}:prepareQuery",
        {
            "query": "SELECT _key FROM t1(as_of => @t)",
            "paramTypes": {"t": {"timestampType": {}}},
        },
    )
    body = {"preparedQuery": prepared["preparedQuery"], "params": {"t": {}}}
    assert await google.refused("POST", QUERY, body) == "INVALID_ARGUMENT"


async def test_rows_over_the_batch_size_are_sent_in_separate_batches(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_world(google)
    monkeypatch.setattr(wire, "MAX_BATCH_BYTES", 1)
    messages = await google.ok("POST", QUERY, {"query": "SELECT _key FROM t1", "params": {}})
    assert len([message for message in messages if "results" in message]) == 3
    assert batch_rows(messages[1:], 1) == [[b"r1"], [b"r2"], [b"r3"]]


def direct_call(cloud_settings: Settings, session: AsyncSession) -> Call:
    request = Request("POST", "/v2/x", "", {}, b"", "req-test")
    return Call(request=request, session=session, settings=cloud_settings, now=datetime.now(UTC))


def plan_of(text: str, inner: Plan | None = None) -> Plan:
    return Plan(parse(text), ev.Env(), [("k", ev.BYTES)], None, inner)


async def test_a_plan_with_no_source_is_refused_by_the_run(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    async with cloud.state.sessions.begin() as session:
        call = direct_call(cloud_settings, session)
        with pytest.raises(Refused) as caught:
            await google_bt_sql.run(call, plan_of("SELECT _key AS k FROM t1"), None, 10, 10)
    assert caught.value.code == "INVALID_ARGUMENT"


async def test_a_view_plan_cannot_be_resumed_by_the_run(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    outer = plan_of("SELECT k FROM lv1", inner=plan_of("SELECT _key AS k FROM t1"))
    async with cloud.state.sessions.begin() as session:
        call = direct_call(cloud_settings, session)
        with pytest.raises(Refused) as caught:
            await google_bt_sql.run(call, outer, b"x", 10, 10)
    assert caught.value.code == "UNIMPLEMENTED"


async def test_a_view_plan_cannot_be_read_as_of_a_time_by_the_run(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    text = "SELECT k FROM lv1(as_of => TIMESTAMP('2000-01-01T00:00:00Z'))"
    outer = plan_of(text, inner=plan_of("SELECT _key AS k FROM t1"))
    async with cloud.state.sessions.begin() as session:
        call = direct_call(cloud_settings, session)
        with pytest.raises(Refused) as caught:
            await google_bt_sql.run(call, outer, None, 10, 10)
    assert caught.value.code == "INVALID_ARGUMENT"


async def test_an_unnamed_expression_column_is_named_by_its_place(google: Google) -> None:
    await make_world(google)
    messages = await google.ok("POST", QUERY, {"query": "SELECT 'x' FROM t1", "params": {}})
    names = [column["name"] for column in messages[0]["metadata"]["protoSchema"]["columns"]]
    assert names == ["column0"]


async def test_a_logical_view_must_name_each_cell_column_with_as(google: Google) -> None:
    await make_world(google)
    view = {"query": "SELECT cf['q'] FROM t1"}
    refused = await google.refused(
        "POST", f"{BASE}/{INSTANCE}/logicalViews", view, "logicalViewId=lv2"
    )
    assert refused == "INVALID_ARGUMENT"
