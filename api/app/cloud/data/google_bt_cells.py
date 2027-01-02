"""Bigtable cells in Postgres: the lookups, the row locks, the mutations, the GC rules and the JSON.

A mutation of a row runs under a lock of that row, so two writers of one row take turns, and the
GC rules are applied when cells are read and when a row is written. Row keys are bytes; a row key
and a qualifier together must fit one Postgres index entry, so a long pair is refused.
"""

import math
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.data import google_bt_agg as agg
from app.cloud.data import google_bt_changes as changes
from app.cloud.data import google_names as n
from app.cloud.data.google_bt_filters import Cell, row_order
from app.cloud.data.google_bt_numbers import whole
from app.cloud.data.google_names import Scope
from app.cloud.data.google_values import b64, b64_text
from app.cloud.data.tables_google import BigtableCell, BigtableInstance, BigtableTable

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# A row key, family and qualifier together must fit one Postgres index entry (about 2,700 bytes).
MAX_KEY_BYTES = 2000
MAX_VALUE_BYTES = 100 * 1024 * 1024
LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))")


def micros(moment: datetime) -> int:
    return (moment - EPOCH) // timedelta(microseconds=1)


def bad(message: str) -> Refused:
    return Refused("INVALID_ARGUMENT", message, 400)


def duration_micros(text_value: Any) -> int:
    """A Duration in JSON form, such as `3600s` or `1.5s`, in microseconds."""
    if not isinstance(text_value, str) or not text_value.endswith("s"):
        raise bad("A duration is a number of seconds ending in s, such as 3600s.")
    try:
        seconds = float(text_value[:-1])
    except ValueError:
        raise bad("A duration is a number of seconds ending in s, such as 3600s.") from None
    # NaN and infinity are not durations, and a huge number is refused before it is multiplied.
    if not math.isfinite(seconds) or abs(seconds) > 1e12:
        raise bad("A duration is a number of seconds ending in s, such as 3600s.")
    return round(seconds * 1_000_000)


def _rule_keeps(rule: dict[str, Any], index: int, cell: Cell, now: int) -> bool:
    if "maxNumVersions" in rule:
        return index < int(rule["maxNumVersions"])
    if "maxAge" in rule:
        return cell.ts >= now - duration_micros(rule["maxAge"])
    if "intersection" in rule:
        return all(
            _rule_keeps(sub, index, cell, now) for sub in rule["intersection"].get("rules", [])
        )
    # The last kind left is a union: a rule of any other kind is refused when the family is made.
    return any(_rule_keeps(sub, index, cell, now) for sub in rule["union"].get("rules", []))


def gc_filter(families: dict[str, Any], cells: list[Cell], now: int) -> list[Cell]:
    """The cells the GC rules keep. Each column is judged on its own, newest version first."""
    kept: list[Cell] = []
    groups: dict[tuple[str, bytes], list[Cell]] = {}
    for cell in row_order(cells):
        groups.setdefault((cell.family, cell.qualifier), []).append(cell)
    for (family, _), group in groups.items():
        rule = (families.get(family) or {}).get("gcRule")
        if not rule:
            kept.extend(group)
            continue
        kept.extend(cell for index, cell in enumerate(group) if _rule_keeps(rule, index, cell, now))
    return row_order(kept)


async def instance_row(session: AsyncSession, project: str, instance_id: str) -> BigtableInstance:
    row = await session.scalar(
        select(BigtableInstance).where(
            BigtableInstance.project == project, BigtableInstance.instance_id == instance_id
        )
    )
    if row is None:
        raise n.missing(f"Instance projects/{project}/instances/{instance_id} is not found.")
    return row


async def table_row(
    session: AsyncSession, caller: Scope, name: str
) -> tuple[BigtableInstance, BigtableTable]:
    project, instance_id, table_id = n.table_parts(name)
    n.allowed(caller.bigtable_prefix, table_id)
    instance = await instance_row(session, project, instance_id)
    table = await session.scalar(
        select(BigtableTable).where(
            BigtableTable.instance_id == instance.id,
            BigtableTable.table_id == table_id,
            BigtableTable.deleted_at.is_(None),
        )
    )
    if table is None:
        raise n.missing(f"Table {name} is not found.")
    return instance, table


async def lock_key(session: AsyncSession, key: str) -> None:
    """Waits for the other writers of one key, until this transaction ends."""
    await session.execute(LOCK, {"key": key})


async def lock_row(session: AsyncSession, table: BigtableTable, row_key: bytes) -> None:
    await lock_key(session, f"bigtable:{table.id}:{row_key.hex()}")


async def add_new(session: AsyncSession, row: Any, message: str) -> None:
    """Adds a new row inside a savepoint, so that two creates of one ID race to a 409, not a 500."""
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:
        raise Refused("ALREADY_EXISTS", message, 409) from None


async def row_cells(session: AsyncSession, table: BigtableTable, row_key: bytes) -> list[Cell]:
    rows = (
        (
            await session.execute(
                select(BigtableCell).where(
                    BigtableCell.table_id == table.id, BigtableCell.row_key == row_key
                )
            )
        )
        .scalars()
        .all()
    )
    return row_order([to_cell(row) for row in rows])


def to_cell(row: BigtableCell) -> Cell:
    return Cell(row.family, row.qualifier, row.ts, row.value, tuple(row.labels or []))


def row_json(row_key: bytes, cells: list[Cell]) -> dict[str, Any]:
    """A Row: families in name order, columns by qualifier, cells newest first."""
    families: list[dict[str, Any]] = []
    for cell in row_order(cells):
        if not families or families[-1]["name"] != cell.family:
            families.append({"name": cell.family, "columns": []})
        columns = families[-1]["columns"]
        if not columns or b64_text(cell.qualifier) != columns[-1]["qualifier"]:
            columns.append({"qualifier": b64_text(cell.qualifier), "cells": []})
        columns[-1]["cells"].append(
            {
                "timestampMicros": str(cell.ts),
                "value": b64_text(cell.value),
                "labels": list(cell.labels),
            }
        )
    return {"key": b64_text(row_key), "families": families}


def chunks_of(row_key: bytes, cells: list[Cell]) -> list[dict[str, Any]]:
    """The CellChunk records of one row. The last one carries commitRow."""
    out: list[dict[str, Any]] = []
    ordered = row_order(cells)
    for index, cell in enumerate(ordered):
        out.append(
            {
                "rowKey": b64_text(row_key),
                "familyName": cell.family,
                "qualifier": b64_text(cell.qualifier),
                "timestampMicros": str(cell.ts),
                "value": b64_text(cell.value),
                "labels": list(cell.labels),
                "commitRow": index == len(ordered) - 1,
            }
        )
    return out


def check_key(row_key: bytes, family: str, qualifier: bytes) -> None:
    if not row_key or len(row_key) > 4096:
        raise bad("A row key is 1 to 4,096 bytes.")
    if len(row_key) + len(family.encode()) + len(qualifier) > MAX_KEY_BYTES:
        raise bad("A row key, family and qualifier together are at most 2,000 bytes here.")


def cell_parts(
    table: BigtableTable, row_key: bytes, body: dict[str, Any], now: int
) -> tuple[str, bytes, int, bytes]:
    """The checked family, qualifier, applied time and value of one SetCell."""
    family = body.get("familyName", "")
    if family not in table.column_families:
        raise bad(f"Column family {family} is not in the table.")
    if agg.aggregate_kind(table.column_families[family]) is not None:
        raise bad("A cell of an aggregate family changes only by addToCell or mergeToCell.")
    qualifier = b64(body.get("columnQualifier", ""))
    value = b64(body.get("value", ""))
    if len(value) > MAX_VALUE_BYTES:
        raise bad("A cell value is at most 100 MiB.")
    check_key(row_key, family, qualifier)
    ts = whole(body.get("timestampMicros") or -1, "timestampMicros")
    if ts == -1:
        ts = now
    if table.granularity == "MILLIS":
        if ts % 1000 and ts != now:
            raise bad("A timestamp must match the table's granularity, milliseconds here.")
        ts = ts // 1000 * 1000
    return family, qualifier, ts, value


def set_cell(table: BigtableTable, row_key: bytes, body: dict[str, Any], now: int) -> Any:
    family, qualifier, ts, value = cell_parts(table, row_key, body, now)
    return upsert(table, row_key, family, qualifier, ts, value)


def upsert(
    table: BigtableTable, row_key: bytes, family: str, qualifier: bytes, ts: int, value: bytes
) -> Any:
    """Writes one cell, replacing the value of the same version. Aggregate cells use it too."""
    stmt = insert(BigtableCell).values(
        table_id=table.id,
        row_key=row_key,
        family=family,
        qualifier=qualifier,
        ts=ts,
        value=value,
        labels=[],
    )
    return stmt.on_conflict_do_update(
        index_elements=[
            BigtableCell.table_id,
            BigtableCell.row_key,
            BigtableCell.family,
            BigtableCell.qualifier,
            BigtableCell.ts,
        ],
        set_={"value": stmt.excluded.value, "labels": stmt.excluded.labels},
    )


async def apply_mutations(
    session: AsyncSession,
    table: BigtableTable,
    row_key: bytes,
    mutations: list[dict[str, Any]],
    now: int,
) -> None:
    """Applies the mutations of one row in order, then applies the GC rules to that row.

    The mutations as applied go to the change log when the table has a change stream.
    """
    logged: list[dict[str, Any]] = []
    for mutation in mutations:
        if "setCell" in mutation:
            body = mutation["setCell"]
            family, qualifier, ts, value = cell_parts(table, row_key, body, now)
            await session.execute(set_cell(table, row_key, body, now))
            logged.append(
                {
                    "setCell": {
                        "familyName": family,
                        "columnQualifier": body.get("columnQualifier", ""),
                        "timestampMicros": str(ts),
                        "value": body.get("value", ""),
                    }
                }
            )
        elif "deleteFromColumn" in mutation:
            await _delete_column(session, table, row_key, mutation["deleteFromColumn"])
            logged.append(mutation)
        elif "deleteFromFamily" in mutation:
            family = mutation["deleteFromFamily"].get("familyName", "")
            await session.execute(
                delete(BigtableCell).where(
                    BigtableCell.table_id == table.id,
                    BigtableCell.row_key == row_key,
                    BigtableCell.family == family,
                )
            )
            logged.append(mutation)
        elif "deleteFromRow" in mutation:
            await session.execute(
                delete(BigtableCell).where(
                    BigtableCell.table_id == table.id, BigtableCell.row_key == row_key
                )
            )
            logged.append(mutation)
        elif "addToCell" in mutation or "mergeToCell" in mutation:
            kind_name = "addToCell" if "addToCell" in mutation else "mergeToCell"
            logged_set = await _aggregate(
                session, table, row_key, kind_name, mutation[kind_name], now
            )
            if logged_set is not None:
                logged.append(logged_set)
        else:
            raise bad("A mutation is setCell, deleteFromColumn, deleteFromFamily or deleteFromRow.")
    await _prune(session, table, row_key, now)
    await changes.record(session, table, row_key, logged, now)


async def _aggregate(
    session: AsyncSession,
    table: BigtableTable,
    row_key: bytes,
    kind_name: str,
    body: dict[str, Any],
    now: int,
) -> dict[str, Any] | None:
    """Adds one input to an aggregate cell, or merges a state into it. Returns the SetCell the
    change log records: the new state. A NULL merge changes nothing and returns None."""
    families = table.column_families or {}
    family, qualifier, ts, number = agg.mutation_parts(kind_name, body, families, table.granularity)
    if number is None:
        return None
    current = await session.scalar(
        select(BigtableCell.value).where(
            BigtableCell.table_id == table.id,
            BigtableCell.row_key == row_key,
            BigtableCell.family == family,
            BigtableCell.qualifier == qualifier,
            BigtableCell.ts == ts,
        )
    )
    state = agg.combine(agg.aggregate_kind(families[family]) or "sum", current, number)
    await session.execute(upsert(table, row_key, family, qualifier, ts, state))
    return {
        "setCell": {
            "familyName": family,
            "columnQualifier": b64_text(qualifier),
            "timestampMicros": str(ts),
            "value": b64_text(state),
        }
    }


async def _delete_column(
    session: AsyncSession, table: BigtableTable, row_key: bytes, body: dict[str, Any]
) -> None:
    qualifier = b64(body.get("columnQualifier", ""))
    window = body.get("timeRange") or {}
    start = whole(window.get("startTimestampMicros") or 0, "startTimestampMicros")
    end = whole(window.get("endTimestampMicros") or 2**63 - 1, "endTimestampMicros")
    await session.execute(
        delete(BigtableCell).where(
            BigtableCell.table_id == table.id,
            BigtableCell.row_key == row_key,
            BigtableCell.family == body.get("familyName", ""),
            BigtableCell.qualifier == qualifier,
            BigtableCell.ts >= start,
            BigtableCell.ts < end,
        )
    )


async def _prune(session: AsyncSession, table: BigtableTable, row_key: bytes, now: int) -> None:
    """Deletes the cells of the row that the GC rules no longer keep."""
    families = table.column_families or {}
    if not any((spec or {}).get("gcRule") for spec in families.values()):
        return
    cells = await row_cells(session, table, row_key)
    kept = {(c.family, c.qualifier, c.ts) for c in gc_filter(families, cells, now)}
    for cell in cells:
        if (cell.family, cell.qualifier, cell.ts) not in kept:
            await session.execute(
                delete(BigtableCell).where(
                    BigtableCell.table_id == table.id,
                    BigtableCell.row_key == row_key,
                    BigtableCell.family == cell.family,
                    BigtableCell.qualifier == cell.qualifier,
                    BigtableCell.ts == cell.ts,
                )
            )


def shown(table: BigtableTable, cells: list[Cell], now: int) -> list[Cell]:
    """The cells a read shows: the GC rules applied, as if pruning had already run."""
    return gc_filter(table.column_families or {}, cells, now)
