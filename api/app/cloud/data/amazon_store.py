"""Reads and writes of items, with their index entries, point-in-time history and stream records.

A write first takes the item's row with `lock_row`: the row is created empty if it is not there
(an empty `attrs` means no item), and it is locked with SELECT ... FOR UPDATE. Two writers of one
key therefore run one after the other, and a condition is checked against the row the writer
holds. A refused call undoes the empty row with the rest of its transaction.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.data import amazon_keys as keys
from app.cloud.data import amazon_types as types
from app.cloud.data.tables_amazon import (
    DynamoIndex,
    DynamoIndexItem,
    DynamoItem,
    DynamoItemChange,
    DynamoStream,
    DynamoStreamRecord,
    DynamoTable,
)

Item = dict[str, Any]


def _key_filter(row_table: int, parts: keys.KeyParts) -> list[Any]:
    return [
        DynamoItem.table_id == row_table,
        DynamoItem.hk == parts.hk_text,
        DynamoItem.rk_key == parts.rk_key,
    ]


def locked_row(row_table: int, parts: keys.KeyParts) -> Any:
    """The item's row with its lock. populate_existing makes the read take the committed values:
    a row this session read before the lock (a sweep's list, say) may be stale by now."""
    return (
        select(DynamoItem)
        .where(*_key_filter(row_table, parts))
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def indexes_of(session: AsyncSession, table: DynamoTable) -> list[DynamoIndex]:
    found = await session.execute(
        select(DynamoIndex).where(DynamoIndex.table_id == table.id).order_by(DynamoIndex.id)
    )
    return list(found.scalars())


async def read_item(session: AsyncSession, table: DynamoTable, parts: keys.KeyParts) -> Item | None:
    """The committed item, or None. Reads take no lock."""
    row = await session.execute(select(DynamoItem).where(*_key_filter(table.id, parts)))
    found = row.scalar_one_or_none()
    return found.attrs if found is not None and found.attrs else None


class Store:
    """The writes of one call against one table."""

    def __init__(
        self, session: AsyncSession, table: DynamoTable, indexes: list[DynamoIndex], now: datetime
    ) -> None:
        self.session = session
        self.table = table
        self.indexes = indexes
        self.now = now
        self._stream_id: int | None = None

    async def lock_row(self, parts: keys.KeyParts) -> DynamoItem:
        """The item's row, locked for this transaction. Creates an empty one when the item is
        absent, so that a concurrent insert of the same key waits for this transaction."""
        await self.session.execute(
            pg_insert(DynamoItem)
            .values(
                table_id=self.table.id,
                hk=parts.hk_text,
                rk_key=parts.rk_key,
                attrs={},
                size=0,
                **parts.rk_cols,
            )
            .on_conflict_do_nothing(index_elements=["table_id", "hk", "rk_key"])
        )
        found = await self.session.execute(locked_row(self.table.id, parts))
        return found.scalar_one()

    async def commit(
        self, parts: keys.KeyParts, row: DynamoItem, after: Item | None, service: bool = False
    ) -> None:
        """Writes the item's new image (None deletes it), its index entries, its history and
        its stream record. `row` is the locked row from lock_row."""
        before = row.attrs or None
        if before is None and after is None:
            await self.session.delete(row)
            await self.session.flush()
            return
        if after is None:
            await self.session.execute(
                delete(DynamoIndexItem).where(DynamoIndexItem.base_id == row.id)
            )
            await self.session.delete(row)
            await self.session.flush()
        else:
            row.attrs = after
            row.size = types.item_size(after)
            await self.session.execute(
                delete(DynamoIndexItem).where(DynamoIndexItem.base_id == row.id)
            )
            await self._index(row, parts, after)
        if self.table.pitr_enabled:
            self.session.add(
                DynamoItemChange(
                    table_id=self.table.id,
                    hk=parts.hk_text,
                    rk_key=parts.rk_key,
                    changed_at=self.now,
                    before=before,
                )
            )
        await self._stream(parts, before, after, service)

    async def _index(self, row: DynamoItem, parts: keys.KeyParts, item: Item) -> None:
        for index in self.indexes:
            entry = keys.index_entry(self.table, index, item, parts)
            if entry is None:
                continue
            self.session.add(
                DynamoIndexItem(
                    index_id=index.id,
                    table_id=self.table.id,
                    base_id=row.id,
                    hk=entry["hk"],
                    base_hk=entry["base_hk"],
                    base_rk_key=entry["base_rk_key"],
                    projected=entry["projected"],
                    **entry["rk_cols"],
                )
            )
        await self.session.flush()

    async def _stream(
        self, parts: keys.KeyParts, before: Item | None, after: Item | None, service: bool
    ) -> None:
        if not (self.table.stream_enabled and self.table.stream_label):
            return
        event = "INSERT" if before is None else "REMOVE" if after is None else "MODIFY"
        view = self.table.stream_view or "KEYS_ONLY"
        old_image = before if view in ("OLD_IMAGE", "NEW_AND_OLD_IMAGES") else None
        new_image = after if view in ("NEW_IMAGE", "NEW_AND_OLD_IMAGES") else None
        keys_image = parts.attrs(keys.key_names(self.table))
        record = {"keys": keys_image, "old_image": old_image, "new_image": new_image}
        if view == "KEYS_ONLY":
            size = types.item_size(keys_image)
        else:
            size = sum(types.item_size(image) for image in (before, after) if image)
        self.session.add(
            DynamoStreamRecord(
                stream_id=await self._stream_row(),
                event=event,
                size=size,
                service=service,
                **record,
            )
        )
        await self.session.flush()

    async def _stream_row(self) -> int:
        if self._stream_id is None:
            found = await self.session.execute(
                select(DynamoStream.id).where(DynamoStream.label == self.table.stream_label)
            )
            self._stream_id = found.scalar_one()
        return self._stream_id
