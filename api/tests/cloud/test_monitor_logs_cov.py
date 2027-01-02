"""Log-entry paths that no other test reaches: a batch of events over its size is refused as a
whole; a read that keeps nothing goes on to the next chunk and stops when the rows run out, and the
budget counts every row read; a purge that uses all its rounds stops there; and a budget that is
given its start time does not read the clock."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.monitor import logs
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem
from app.models import CloudLogEntry

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
MINUTE = timedelta(seconds=60)


async def test_batch_over_its_size_is_refused_as_a_whole(app: FastAPI) -> None:
    async with app.state.sessions() as session:
        group, _ = await logs.ensure_group(session, "amazon", "", "batch-size")
        events = [logs.Event(NOW, "0123456789"), logs.Event(NOW, "0123456789")]
        with pytest.raises(Problem, match="together are larger than 15 bytes"):
            await logs.write(session, group, events, now=NOW, max_event=100, max_batch=15)
        await session.rollback()


async def test_read_that_keeps_nothing_moves_on_until_the_rows_run_out(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(logs, "CHUNK", 2)
    async with app.state.sessions() as session:
        group, _ = await logs.ensure_group(session, "amazon", "", "scan-empty")
        events = [logs.Event(NOW + index * MINUTE, f"line {index}") for index in range(5)]
        await logs.write(session, group, events, now=NOW, max_event=100, max_batch=10_000)
        await session.commit()

    async def reject_all(rows: list[CloudLogEntry]) -> list[bool]:
        return [False] * len(rows)

    budget = Budget()
    async with app.state.sessions() as session:
        group = await logs.find_group(session, "amazon", "", "scan-empty")
        assert group is not None
        kept, after = await logs.scan(session, group, reject_all, budget, limit=3)
    assert kept == []
    assert after is None
    assert budget.read == 5


async def test_purge_stops_after_its_rounds_even_with_more_to_remove(
    app: FastAPI,
) -> None:
    async with app.state.sessions() as session:
        group, _ = await logs.ensure_group(session, "amazon", "", "purge-rounds")
        group.retention_days = 1
        events = [logs.Event(NOW - 10 * MINUTE * index, f"old {index}") for index in range(4)]
        await logs.write(session, group, events, now=NOW, max_event=100, max_batch=10_000)
        await session.commit()
    async with app.state.sessions() as session:
        removed = await logs.remove_expired(session, NOW + timedelta(days=5), batch=2, rounds=1)
        await session.commit()
    async with app.state.sessions() as session:
        left = (await session.scalars(select(CloudLogEntry.id))).all()
    assert removed == 2
    assert len(left) == 2


def test_budget_keeps_the_start_time_it_is_given() -> None:
    def clock() -> float:
        raise AssertionError("the clock must not be read when a start is given")

    budget = Budget(clock=clock, started=12.5)
    assert budget.started == 12.5
