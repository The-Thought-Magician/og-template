"""Bigtable's change streams through the HTTP door on Postgres: the change log of a table with a
stream, the reads that replay it, the continuation tokens, the end time, and the sweep.

Runs through the REST door like the other Bigtable tests; the gRPC server is another agent's.
"""

import base64
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, update

from app.cloud.data.google_bt_changes import sweep
from app.cloud.data.tables_google import BigtableChangeLog

from .data_google_support import Google, google, google_on  # noqa: F401
from .test_data_google_bigtable_more import BASE, INSTANCE, TABLE, make_instance, make_table

STREAMED = f"{INSTANCE}/tables/s1"
EARLY = "2000-01-01T00:00:00.000000Z"
LATE = "2999-01-01T00:00:00.000000Z"


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def set_cell(qualifier: str, value: str) -> dict:
    return {"setCell": {"familyName": "cf", "columnQualifier": b64(qualifier), "value": b64(value)}}


@pytest.fixture(autouse=True)
async def instance(google: Google) -> None:
    """The instance that every test of the streams is on."""
    await make_instance(google)


async def make_streamed(google: Google, kept: str = "3600s") -> None:
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/tables",
        {
            "tableId": "s1",
            "table": {
                "columnFamilies": {"cf": {}},
                "changeStreamConfig": {"retentionPeriod": kept},
            },
        },
    )


async def write(google: Google, table: str, row: str, *mutations: dict) -> None:
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/tables/{table}:mutateRow",
        {
            "rowKey": b64(row),
            "mutations": list(mutations),
        },
    )


async def read(google: Google, table: str, **body: object) -> list[dict]:
    return await google.ok("POST", f"{BASE}/{INSTANCE}/tables/{table}:readChangeStream", body)


def changes_of(messages: list[dict]) -> list[dict]:
    return [m["dataChange"] for m in messages if "dataChange" in m]


def close_of(messages: list[dict]) -> dict:
    return messages[-1]["closeStream"]


async def test_table_keeps_its_change_stream_setting(google: Google) -> None:
    await make_streamed(google)
    got = await google.ok("GET", f"{BASE}/{STREAMED}")
    assert got["changeStreamConfig"] == {"retentionPeriod": "3600s"}
    await google.ok(
        "PATCH", f"{BASE}/{STREAMED}", {"changeStreamConfig": None}, "updateMask=changeStreamConfig"
    )
    assert "changeStreamConfig" not in await google.ok("GET", f"{BASE}/{STREAMED}")


async def test_a_retention_over_seven_days_is_refused(google: Google) -> None:
    refused = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/tables",
        {
            "tableId": "s2",
            "table": {
                "columnFamilies": {"cf": {}},
                "changeStreamConfig": {"retentionPeriod": "604801s"},
            },
        },
    )
    assert refused == "INVALID_ARGUMENT"


async def test_writes_are_replayed_in_order_then_a_heartbeat_and_a_close(google: Google) -> None:
    await make_streamed(google)
    await write(google, "s1", "a", set_cell("q", "1"))
    await write(google, "s1", "b", set_cell("q", "2"))
    messages = await read(google, "s1", startTime=EARLY, partition={"rowRange": {}})
    changes = changes_of(messages)
    assert [c["rowKey"] for c in changes] == [b64("a"), b64("b")]
    assert changes[0]["type"] == "USER"
    assert changes[0]["chunks"][0]["mutation"]["setCell"]["value"] == b64("1")
    assert messages[-2]["heartbeat"]["continuationToken"]["partition"] == {"rowRange": {}}
    assert len(close_of(messages)["continuationTokens"]) == 1


async def test_a_continuation_token_reads_on_from_where_the_last_read_stopped(
    google: Google,
) -> None:
    await make_streamed(google)
    await write(google, "s1", "a", set_cell("q", "1"))
    first = await read(google, "s1", startTime=EARLY)
    token = close_of(first)["continuationTokens"][0]
    await write(google, "s1", "c", set_cell("q", "3"))
    again = await read(google, "s1", continuationTokens={"tokens": [token]})
    assert [c["rowKey"] for c in changes_of(again)] == [b64("c")]


async def test_an_end_time_that_has_passed_finishes_the_stream(google: Google) -> None:
    await make_streamed(google)
    await write(google, "s1", "a", set_cell("q", "1"))
    done = await read(google, "s1", startTime=EARLY, endTime="2000-06-01T00:00:00.000000Z")
    assert changes_of(done) == []
    assert close_of(done)["continuationTokens"] == []
    assert close_of(done)["status"] == {"code": 0}


async def test_a_read_before_the_end_time_has_a_token_to_go_on(google: Google) -> None:
    await make_streamed(google)
    await write(google, "s1", "a", set_cell("q", "1"))
    open_end = await read(google, "s1", startTime=EARLY, endTime=LATE)
    assert [c["rowKey"] for c in changes_of(open_end)] == [b64("a")]
    assert len(close_of(open_end)["continuationTokens"]) == 1


async def test_a_row_range_limits_what_is_replayed(google: Google) -> None:
    await make_streamed(google)
    await write(google, "s1", "a", set_cell("q", "1"))
    await write(google, "s1", "m", set_cell("q", "2"))
    part = {"rowRange": {"startKeyClosed": b64("b"), "endKeyOpen": b64("z")}}
    picked = await read(google, "s1", startTime=EARLY, partition=part)
    assert [c["rowKey"] for c in changes_of(picked)] == [b64("m")]


async def test_deletes_are_logged_as_the_mutation_applied(google: Google) -> None:
    await make_streamed(google)
    await write(google, "s1", "a", set_cell("q", "1"), {"deleteFromRow": {}})
    changes = changes_of(await read(google, "s1", startTime=EARLY))
    assert "deleteFromRow" in changes[0]["chunks"][1]["mutation"]


async def test_read_modify_write_is_logged_as_a_set_cell(google: Google) -> None:
    await make_streamed(google)
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/tables/s1:readModifyWriteRow",
        {
            "rowKey": b64("r"),
            "rules": [{"familyName": "cf", "columnQualifier": b64("n"), "appendValue": b64("x")}],
        },
    )
    changes = changes_of(await read(google, "s1", startTime=EARLY))
    assert "setCell" in changes[0]["chunks"][0]["mutation"]


async def test_reads_need_a_stream_on_the_table_and_a_valid_token(google: Google) -> None:
    await make_table(google)
    assert (
        await google.refused("POST", f"{BASE}/{TABLE}:readChangeStream", {"startTime": EARLY})
        == "FAILED_PRECONDITION"
    )
    await make_streamed(google)
    assert (
        await google.refused(
            "POST",
            f"{BASE}/{INSTANCE}/tables/s1:readChangeStream",
            {"continuationTokens": {"tokens": [{"token": "not-a-token"}]}},
        )
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused("POST", f"{BASE}/{INSTANCE}/tables/s1:readChangeStream", {})
        == "INVALID_ARGUMENT"
    )


async def test_a_token_of_another_table_is_refused(google: Google) -> None:
    await make_streamed(google)
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/tables",
        {
            "tableId": "s3",
            "table": {
                "columnFamilies": {"cf": {}},
                "changeStreamConfig": {"retentionPeriod": "60s"},
            },
        },
    )
    await write(google, "s1", "a", set_cell("q", "1"))
    token = close_of(await read(google, "s1", startTime=EARLY))["continuationTokens"][0]
    refused = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/tables/s3:readChangeStream",
        {"continuationTokens": {"tokens": [token]}},
    )
    assert refused == "INVALID_ARGUMENT"


async def test_the_partition_covers_the_whole_table(google: Google) -> None:
    await make_streamed(google)
    answer = await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/tables/s1:readChangeStream",
        {"startTime": EARLY, "partition": {"rowRange": {}}},
    )
    assert answer[-1]["closeStream"]["newPartitions"] == []


async def test_the_sweep_drops_log_entries_older_than_the_retention(
    google: Google, cloud: FastAPI
) -> None:
    await make_streamed(google)
    await write(google, "s1", "a", set_cell("q", "1"))
    old = datetime.now(UTC) - timedelta(hours=2)
    async with cloud.state.sessions.begin() as session:
        await session.execute(
            update(BigtableChangeLog).values(commit_ts=int(old.timestamp() * 1_000_000))
        )
    async with cloud.state.sessions.begin() as session:
        await sweep(session, datetime.now(UTC))
    async with cloud.state.sessions.begin() as session:
        left = await session.scalar(select(func.count()).select_from(BigtableChangeLog))
    assert left == 0
