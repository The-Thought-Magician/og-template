"""Bigtable's change streams through the HTTP door, on Postgres: a row range with an open start or a
closed end picks the rows it names, and a continuation token is one token and a text."""

from datetime import UTC, datetime

from fastapi import FastAPI

from app.cloud.call import Call, Request
from app.cloud.data import google_bigtable
from app.cloud.data.google_names import Scope
from app.config import Settings

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_bigtable_more import BASE, INSTANCE
from .test_data_google_bigtable_streams import (  # noqa: F401
    EARLY,
    b64,
    changes_of,
    instance,
    make_streamed,
    read,
    set_cell,
    write,
)


async def write_three_rows(google: Google) -> None:
    await make_streamed(google)
    for row in ("a", "m", "z"):
        await write(google, "s1", row, set_cell("q", row))


async def test_an_open_start_key_leaves_out_the_row_it_names(google: Google) -> None:
    await write_three_rows(google)
    part = {"rowRange": {"startKeyOpen": b64("a")}}
    picked = await read(google, "s1", startTime=EARLY, partition=part)
    assert [c["rowKey"] for c in changes_of(picked)] == [b64("m"), b64("z")]


async def test_a_closed_end_key_keeps_the_row_it_names(google: Google) -> None:
    await write_three_rows(google)
    part = {"rowRange": {"endKeyClosed": b64("m")}}
    picked = await read(google, "s1", startTime=EARLY, partition=part)
    assert [c["rowKey"] for c in changes_of(picked)] == [b64("a"), b64("m")]


async def test_a_continuation_token_that_is_not_text_is_refused(google: Google) -> None:
    await make_streamed(google)
    body = {"continuationTokens": {"tokens": [{"token": 7}]}}
    refused = await google.refused("POST", f"{BASE}/{INSTANCE}/tables/s1:readChangeStream", body)
    assert refused == "INVALID_ARGUMENT"


async def test_two_continuation_tokens_in_one_read_are_refused(google: Google) -> None:
    await make_streamed(google)
    await write(google, "s1", "a", set_cell("q", "1"))
    first = await read(google, "s1", startTime=EARLY)
    token = first[-1]["closeStream"]["continuationTokens"][0]
    body = {"continuationTokens": {"tokens": [token, token]}}
    refused = await google.refused("POST", f"{BASE}/{INSTANCE}/tables/s1:readChangeStream", body)
    assert refused == "INVALID_ARGUMENT"


async def test_the_initial_partitions_of_a_streamed_table_are_one_open_range(
    google: Google, cloud: FastAPI, cloud_settings: Settings
) -> None:
    """The partition call names a streamed table, and its one partition has no row range: every
    row is in it."""
    await make_streamed(google)
    request = Request("POST", "/v2/x", "", {}, b"", "req-test")
    async with cloud.state.sessions.begin() as session:
        call = Call(
            request=request, session=session, settings=cloud_settings, now=datetime.now(UTC)
        )
        answer = await google_bigtable.unary(
            call,
            Scope("key", None, ""),
            "GenerateInitialChangeStreamPartitions",
            {"tableName": f"{INSTANCE}/tables/s1"},
        )
    assert answer == [{"partition": {"rowRange": {}}}]
