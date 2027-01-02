"""The entity calls of Table Storage, run in the caller's transaction.

Insert makes a new row, and a second insert of the same keys is refused. Replace and merge check
the ETag the caller sends: a missing If-Match is unconditional, and `*` is the same. A PUT or a
PATCH without If-Match is an upsert, as the service's insert-or-replace and insert-or-merge are.
Every write locks its row, so parallel writers run one after another on the same entity.

A query walks the table in key order, in chunks, and stops at `top` matches, at the row budget or
at the time limit. Then it answers with the key to continue from, so no call reads a whole table.
"""

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.data import azure_codec as codec
from app.cloud.data import azure_filter
from app.cloud.data.azure_errors import Failure, table
from app.cloud.data.tables_azure import AzureEntity, AzureTable

PAGE_LIMIT = 1000
CHUNK = 500


@dataclass(frozen=True)
class Page:
    rows: list[AzureEntity]
    # The key to continue from, exclusive: the last row examined. None when the table is done.
    next_key: tuple[str, str] | None


async def table_row(session: AsyncSession, account: str, name: str) -> AzureTable:
    found = await session.get(AzureTable, (account, name))
    if found is None:
        raise table("TableNotFound", "The table specified does not exist.", 404)
    return found


async def _row(
    session: AsyncSession, account: str, name: str, key: tuple[str, str]
) -> AzureEntity | None:
    stmt = select(AzureEntity).where(
        AzureEntity.account == account,
        AzureEntity.table_name == name,
        AzureEntity.partition_key == key[0],
        AzureEntity.row_key == key[1],
    )
    return await session.scalar(stmt.with_for_update())


def _check(row: AzureEntity, if_match: str | None) -> None:
    """The ETag rule: a missing If-Match or `*` takes any version; another ETag must match."""
    if if_match is None or if_match == "*":
        return
    if codec.etag_of(row.stamp) != if_match:
        raise table(
            "UpdateConditionNotSatisfied", "The update condition specified was not met.", 412
        )


def _missing() -> Failure:
    return table("ResourceNotFound", "The specified resource does not exist.", 404)


async def insert(
    session: AsyncSession, account: str, name: str, body: Any, now: datetime
) -> tuple[AzureEntity, dict[str, Any]]:
    await table_row(session, account, name)
    partition, row_key, props = codec.to_stored(body)
    stamp = codec.next_stamp(None, now)
    row = AzureEntity(
        account=account,
        table_name=name,
        partition_key=partition,
        row_key=row_key,
        stamp=stamp,
        props=props,
    )
    try:
        # A savepoint, so a duplicate key undoes only this insert and the call can still answer.
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:
        raise table("EntityAlreadyExists", "The specified entity already exists.", 409) from None
    return row, codec.to_wire(partition, row_key, stamp, props)


async def write(
    session: AsyncSession,
    account: str,
    name: str,
    key: tuple[str, str],
    body: Any,
    now: datetime,
    *,
    merge: bool,
    if_match: str | None,
    upsert: bool,
) -> AzureEntity:
    """Replace or merge one entity. With `upsert`, a missing entity is made instead."""
    await table_row(session, account, name)
    # A merge or update body may leave the keys out: the address gives them. Keys in the body
    # must still match the address.
    if isinstance(body, dict):
        body = {"PartitionKey": key[0], "RowKey": key[1]} | body
    partition, row_key, props = codec.to_stored(body)
    if (partition, row_key) != key:
        raise table("InvalidInput", "The keys in the body do not match the keys in the address.")
    row = await _row(session, account, name, key)
    if row is None:
        if not upsert:
            raise _missing()
        made = await _make(session, account, name, partition, row_key, props, now)
        if made is not None:
            return made
        # Another request made the entity in this moment, so this write updates it, as an upsert
        # does. Its insert has committed, or the insert here would have waited for it.
        row = await _row(session, account, name, key)
        assert row is not None
    _check(row, if_match)
    row.props = {**row.props, **props} if merge else props
    row.stamp = codec.next_stamp(row.stamp, now)
    await session.flush()
    return row


async def _make(
    session: AsyncSession,
    account: str,
    name: str,
    partition: str,
    row_key: str,
    props: dict[str, Any],
    now: datetime,
) -> AzureEntity | None:
    """Makes a new entity in a savepoint. None when its keys are taken, so another request made it
    first."""
    row = AzureEntity(
        account=account,
        table_name=name,
        partition_key=partition,
        row_key=row_key,
        stamp=codec.next_stamp(None, now),
        props=props,
    )
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:
        return None
    return row


async def delete(
    session: AsyncSession, account: str, name: str, key: tuple[str, str], if_match: str | None
) -> None:
    await table_row(session, account, name)
    row = await _row(session, account, name, key)
    if row is None:
        raise _missing()
    _check(row, if_match)
    await session.delete(row)
    await session.flush()


async def get(session: AsyncSession, account: str, name: str, key: tuple[str, str]) -> AzureEntity:
    await table_row(session, account, name)
    stmt = select(AzureEntity).where(
        AzureEntity.account == account,
        AzureEntity.table_name == name,
        AzureEntity.partition_key == key[0],
        AzureEntity.row_key == key[1],
    )
    row = await session.scalar(stmt)
    if row is None:
        raise _missing()
    return row


def _after(start: tuple[str, str]) -> Any:
    """The rows after a key, in the "C" collation: the bytes of the keys, as the table orders
    them."""
    pk, rk = AzureEntity.partition_key.collate("C"), AzureEntity.row_key.collate("C")
    return or_(pk > start[0], and_(pk == start[0], rk > start[1]))


async def query(
    session: AsyncSession,
    account: str,
    name: str,
    node: azure_filter.Node | None,
    *,
    top: int,
    start: tuple[str, str] | None,
    budget: int,
    seconds: float,
) -> Page:
    """Matches in key order, from `start`, at most `top` of them, and the rows examined."""
    await table_row(session, account, name)
    deadline = time.monotonic() + seconds
    rows: list[AzureEntity] = []
    examined = 0
    cursor = start
    while True:
        key = AzureEntity.partition_key.collate("C"), AzureEntity.row_key.collate("C")
        stmt = (
            select(AzureEntity)
            .where(AzureEntity.account == account, AzureEntity.table_name == name)
            .order_by(*key)
            .limit(CHUNK)
        )
        if cursor is not None:
            stmt = stmt.where(_after(cursor))
        chunk = list(await session.scalars(stmt))
        if not chunk:
            return Page(rows, None)
        for row in chunk:
            examined += 1
            cursor = (row.partition_key, row.row_key)
            if node is None or azure_filter.matches(node, *cursor, row.stamp, row.props):
                rows.append(row)
            if len(rows) >= top or examined >= budget:
                return Page(rows, cursor)
        if time.monotonic() > deadline:
            return Page(rows, cursor)


def shape(row: AzureEntity, select_names: list[str] | None) -> dict[str, Any]:
    """The wire form of a stored row, with only the selected properties when a $select is set."""
    extra = None if select_names is None else codec.select_of(select_names)
    return codec.to_wire(row.partition_key, row.row_key, row.stamp, row.props, extra)


def page_limit(top: int | None) -> int:
    """The page size a query asks for, kept within the service's cap."""
    if top is None:
        return PAGE_LIMIT
    return min(max(top, 1), PAGE_LIMIT)
