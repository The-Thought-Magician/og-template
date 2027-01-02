"""A TIMESTAMP value is a date, and a time with no zone is UTC on this machine as on any other:
a value that is not a date is refused when it is written, and the times of a table's JSON are
UTC whatever this machine's zone is."""

import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.cloud.data.oracle_shape import iso

from .test_data_oracle_borneo import Borneo, borneo  # noqa: F401
from .test_data_oracle_shape_cov import VALUES_DDL, assert_refused, get, make, put


@pytest.fixture
def india_time(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """This machine's clock is in a zone that is not UTC, so a local time would show."""
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


async def test_a_timestamp_that_is_not_a_date_is_refused_when_written(borneo: Borneo) -> None:
    await make(borneo, "vals", VALUES_DDL)
    assert_refused(
        await put(borneo, "vals", {"id": 1, "ts": "last tuesday"}),
        "A TIMESTAMP value must be a date in text.",
    )
    assert_refused(
        await put(borneo, "vals", {"id": 2, "ts": 1700000000}),
        "A TIMESTAMP value must be a date in text.",
    )


async def test_a_timestamp_with_no_zone_is_stored_as_utc(borneo: Borneo, india_time: None) -> None:
    await make(borneo, "vals", VALUES_DDL)
    assert (await put(borneo, "vals", {"id": 3, "ts": "2027-01-01T10:00:00"})).status_code == 200
    got = await get(borneo, "vals", "key=id:3")
    assert got.json()["value"]["ts"] == "2027-01-01T10:00:00Z"


async def test_a_timestamp_with_a_zone_is_stored_as_the_same_instant_in_utc(
    borneo: Borneo, india_time: None
) -> None:
    await make(borneo, "vals", VALUES_DDL)
    assert (
        await put(borneo, "vals", {"id": 4, "ts": "2027-01-01T15:30:00+05:30"})
    ).status_code == 200
    got = await get(borneo, "vals", "key=id:4")
    assert got.json()["value"]["ts"] == "2027-01-01T10:00:00Z"


def test_a_time_with_no_zone_is_written_as_utc_not_local_time(india_time: None) -> None:
    assert iso(datetime(2027, 1, 1, 10, 0)) == "2027-01-01T10:00:00.000Z"


def test_a_time_with_a_zone_is_written_as_the_same_instant_in_utc(india_time: None) -> None:
    moment = datetime(2027, 1, 1, 15, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert iso(moment) == "2027-01-01T10:00:00.000Z"
    assert iso(moment.astimezone(UTC)) == "2027-01-01T10:00:00.000Z"


def test_no_time_is_written_as_none() -> None:
    assert iso(None) is None
