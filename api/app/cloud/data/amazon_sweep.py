"""The background work of the DynamoDB server, run by the server's loop once per round.

- TTL: an item whose TTL attribute holds an epoch time (in seconds) at or before now is deleted,
  as a service delete (its stream record says so). A round deletes at most `ttl_batch` items per
  table, so a round stays short.
- Point-in-time history older than the table's recovery period is removed.
- Stream records older than the stream retention are removed.
- Idempotency tokens older than their keep time are removed.

The functions take the session and the time, so the loop can run them in one transaction each,
and the tests can run them without a clock.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.data import amazon_keys as keys
from app.cloud.data import amazon_types as types
from app.cloud.data.amazon_store import Store, indexes_of
from app.cloud.data.settings_amazon import dynamo_settings
from app.cloud.data.tables_amazon import (
    DynamoItem,
    DynamoItemChange,
    DynamoStreamRecord,
    DynamoTable,
    DynamoToken,
)

# The number from the TTL attribute, read from the JSON form of the item. A value of another
# kind reads as NULL, so it never matches.
TTL_DUE = text("(dynamo_items.attrs -> :attr ->> 'N')::numeric <= :now")


def ttl_due(attrs: dict[str, Any], attribute: str | None, now: datetime) -> bool:
    """The same test as TTL_DUE, made on the item as it is once its row is locked: a writer may
    have moved the TTL time since the row was listed. A value that is not a number never matches."""
    value = attrs.get(attribute) if attribute else None
    if not isinstance(value, dict) or set(value) != {"N"}:
        return False
    return types.decode_number(value["N"]) <= Decimal(str(now.timestamp()))


async def sweep(session: AsyncSession, now: datetime) -> None:
    """Runs every part of the background work once."""
    await expire_items(session, now)
    await trim_history(session, now)
    await trim_streams(session, now)
    await trim_tokens(session, now)


async def expire_items(session: AsyncSession, now: datetime) -> int:
    """Deletes the items whose TTL time has come, and returns how many it deleted."""
    limit = dynamo_settings().ttl_batch
    tables = await session.execute(
        select(DynamoTable).where(
            DynamoTable.ttl_enabled.is_(True), DynamoTable.ttl_attribute.isnot(None)
        )
    )
    deleted = 0
    for table in list(tables.scalars()):
        indexes = await indexes_of(session, table)
        store = Store(session, table, indexes, now)
        due = await session.execute(
            select(DynamoItem)
            .where(
                DynamoItem.table_id == table.id,
                TTL_DUE.bindparams(attr=table.ttl_attribute, now=now.timestamp()),
            )
            .order_by(DynamoItem.id)
            .limit(limit)
        )
        for row in list(due.scalars()):
            parts = keys.parts_from_item(table, row.attrs)
            locked = await store.lock_row(parts)
            if not ttl_due(locked.attrs or {}, table.ttl_attribute, now):
                if not locked.attrs:
                    # Deleted after it was listed: the lock made an empty row, so remove it.
                    await store.commit(parts, locked, None)
                continue
            await store.commit(parts, locked, None, service=True)
            deleted += 1
    return deleted


async def trim_history(session: AsyncSession, now: datetime) -> None:
    """Removes point-in-time history older than the longest recovery period allowed."""
    keep = timedelta(days=dynamo_settings().history_days)
    await session.execute(delete(DynamoItemChange).where(DynamoItemChange.changed_at < now - keep))


async def trim_streams(session: AsyncSession, now: datetime) -> None:
    keep = timedelta(hours=dynamo_settings().stream_hours)
    await session.execute(
        delete(DynamoStreamRecord).where(DynamoStreamRecord.created_at < now - keep)
    )


async def trim_tokens(session: AsyncSession, now: datetime) -> None:
    keep = timedelta(minutes=dynamo_settings().token_minutes)
    await session.execute(delete(DynamoToken).where(DynamoToken.created_at < now - keep))
