"""Bigtable's change log: each write to a table that has a change stream is kept for the stream's
retention, so that ReadChangeStream can replay it in order.

Only writes made by the data calls are logged. Garbage collection of old versions is not logged,
because the cloud reports it as its own kind of change, and that is not built here.
"""

from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.data.tables_google import BigtableChangeLog, BigtableTable

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def micros(moment: datetime) -> int:
    return (moment - EPOCH) // timedelta(microseconds=1)


async def record(
    session: AsyncSession,
    table: BigtableTable,
    row_key: bytes,
    mutations: list[dict[str, Any]],
    now: int,
) -> None:
    """Logs one row's mutations as they were applied, when the table has a change stream."""
    if table.change_stream_retention is None or not mutations:
        return
    session.add(
        BigtableChangeLog(table_id=table.id, commit_ts=now, row_key=row_key, mutations=mutations)
    )
    await session.flush()


async def sweep(session: AsyncSession, now: datetime) -> None:
    """Removes each stream's log entries that are older than its retention."""
    cutoff = micros(now)
    kept = (
        await session.execute(
            select(BigtableTable.id, BigtableTable.change_stream_retention).where(
                BigtableTable.change_stream_retention.is_not(None)
            )
        )
    ).all()
    for table_id, retention in kept:
        await session.execute(
            delete(BigtableChangeLog).where(
                BigtableChangeLog.table_id == table_id,
                BigtableChangeLog.commit_ts < cutoff - cast(int, retention),
            )
        )


async def drop_all(session: AsyncSession, table: BigtableTable) -> None:
    """Empties a table's log, when its change stream is turned off."""
    await session.execute(delete(BigtableChangeLog).where(BigtableChangeLog.table_id == table.id))
