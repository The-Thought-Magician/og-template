"""Rows of Oracle NoSQL: put, get and delete by primary key, with the conditions the SDK sends.

Every write first locks its table's row, so two writers at once run one after the other, and each
condition reads the latest row. A row whose time to live has ended is treated as absent, and a new
write reuses its row so that the version keeps counting up.
"""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.data.oracle_parse import type_of
from app.cloud.data.oracle_shape import check_value, days_of, etag_of, invalid, iso
from app.cloud.data.oracle_sql import ColumnDef
from app.cloud.data.tables_oracle import NosqlRow, NosqlTable

NOT_FOUND = Refused(
    "NotAuthorizedOrNotFound", "The table does not exist, or this key may not use it.", 404
)


@dataclass(frozen=True)
class Outcome:
    """What a write or a read answers, before it is put in the cloud's shape."""

    ok: bool
    row: NosqlRow | None
    previous: NosqlRow | None
    read_units: int
    write_units: int


def columns_of(table: NosqlTable) -> dict[str, ColumnDef]:
    return {
        c["name"]: ColumnDef(
            c["name"], type_of(c["type"]), c["isNullable"], c["hasDefault"], c["default"]
        )
        for c in table.schema.get("columns", [])
    }


def full_value(table: NosqlTable, given: dict[str, Any]) -> dict[str, Any]:
    """Checks every column and fills in the missing ones: their default, or null if nullable."""
    columns = columns_of(table)
    unknown = set(given) - set(columns)
    if unknown:
        raise invalid("A value names a column the table does not have.")
    value: dict[str, Any] = {}
    for name, column in columns.items():
        if name in given:
            value[name] = check_value(column.type, given[name], nullable=column.nullable)
        elif column.has_default:
            value[name] = column.default
        elif column.nullable:
            value[name] = None
        else:
            raise invalid(f"The column {name} is required.")
    return value


def primary_key_of(table: NosqlTable, value: dict[str, Any]) -> str:
    """The primary key as canonical JSON, in key order, so that one text is one row."""
    parts = [value[name] for name in table.schema.get("primary", [])]
    return json.dumps(parts, separators=(",", ":"), ensure_ascii=False)


def key_text(table: NosqlTable, key: dict[str, Any]) -> str:
    """Same as `primary_key_of`, for a key given by name. Every key column must be there."""
    names = table.schema.get("primary", [])
    if set(key) != set(names):
        raise invalid("The key needs every column of the primary key, and no other.")
    return json.dumps([key[name] for name in names], separators=(",", ":"), ensure_ascii=False)


async def find_table(session: AsyncSession, name: str, compartment: str | None) -> NosqlTable:
    """By OCID, or by name within the compartment. A table outside the key's prefix is not found."""
    if name.startswith("ocid1.nosqltable.oc1.."):
        table = await session.get(NosqlTable, name)
    else:
        if compartment is None:
            raise invalid("compartmentId is required to find a table by name.")
        table = await session.scalar(
            select(NosqlTable).where(
                NosqlTable.compartment_id == compartment, NosqlTable.name == name
            )
        )
    if table is None:
        raise NOT_FOUND
    return table


async def lock_table(session: AsyncSession, table: NosqlTable) -> NosqlTable:
    """Holds the table's row until the transaction ends. Every write to the table starts here."""
    # Read again under the lock, so a schema change that committed after the first read is seen.
    locked = await session.scalar(
        select(NosqlTable)
        .where(NosqlTable.id == table.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked is None:
        raise NOT_FOUND
    return locked


async def stored(session: AsyncSession, table: NosqlTable, pkey: str) -> NosqlRow | None:
    """The row whether or not its time to live has ended."""
    return await session.scalar(
        select(NosqlRow).where(NosqlRow.table_id == table.id, NosqlRow.pkey == pkey)
    )


def alive(row: NosqlRow | None, now: datetime) -> NosqlRow | None:
    if row is None or (row.expires_at is not None and row.expires_at <= now):
        return None
    return row


def deadline(
    table: NosqlTable, ttl: int | None, use_default: bool, now: datetime
) -> datetime | None:
    """A row's time to live is in days, as the table's is. Not confirmed: whether a row with no
    time to live of its own takes the table's default, and the unit of the row's `ttl`."""
    days = table.schema.get("ttl_days") if use_default or ttl is None else ttl
    if not days:
        return None
    return now + timedelta(days=days)


async def put(
    session: AsyncSession,
    table: NosqlTable,
    body: dict[str, Any],
    now: datetime,
    if_match: str | None,
) -> Outcome:
    """Writes one row under the option the call names: IF_ABSENT, IF_PRESENT, or none. An
    `if-match` etag must equal the row's current one. A failed condition writes nothing."""
    if body.get("identityCacheSize") is not None:
        raise Refused("OperationNotSupported", "Identity columns are not built yet.", 400)
    table = await lock_table(session, table)
    value = full_value(table, _dict(body, "value"))
    pkey = primary_key_of(table, value)
    previous = await stored(session, table, pkey)
    current = alive(previous, now)
    option = body.get("option")
    if option not in (None, "IF_ABSENT", "IF_PRESENT"):
        raise invalid("option must be IF_ABSENT or IF_PRESENT.")
    failed = (
        (option == "IF_ABSENT" and current is not None)
        or (option == "IF_PRESENT" and current is None)
        or (if_match is not None and (current is None or etag_of(current) != if_match))
    )
    if failed:
        return Outcome(False, None, current, 1, 1)
    ttl = days_of(body.get("ttl"))
    expires = deadline(table, ttl, bool(body.get("isTtlUseTableDefault")), now)
    before = None
    if previous is None:
        row = NosqlRow(table_id=table.id, pkey=pkey, value=value, version=1, expires_at=expires)
        session.add(row)
    else:
        # The row is changed in place, so what it held before is copied for the reply.
        if current is not None:
            before = NosqlRow(
                table_id=previous.table_id,
                pkey=previous.pkey,
                value=previous.value,
                version=previous.version,
                expires_at=previous.expires_at,
                updated_at=previous.updated_at,
            )
        row = previous
        row.value = value
        row.version = previous.version + 1
        row.expires_at = expires
        row.updated_at = now
    await session.flush()
    return Outcome(True, row, before, 0, 1)


async def get(
    session: AsyncSession, table: NosqlTable, key: dict[str, Any], now: datetime
) -> Outcome:
    pkey = key_text(table, key)
    row = alive(await stored(session, table, pkey), now)
    return Outcome(row is not None, row, None, 1, 0)


async def delete(
    session: AsyncSession,
    table: NosqlTable,
    key: dict[str, Any],
    now: datetime,
    if_match: str | None,
) -> Outcome:
    """Removes one row. It reports false, and removes nothing, when the row is absent or its etag
    differs from `if_match`."""
    table = await lock_table(session, table)
    pkey = key_text(table, key)
    current = alive(await stored(session, table, pkey), now)
    if current is None or (if_match is not None and etag_of(current) != if_match):
        return Outcome(False, None, current, 1, 1)
    await session.delete(current)
    await session.flush()
    return Outcome(True, None, current, 1, 1)


def _dict(body: dict[str, Any], name: str) -> dict[str, Any]:
    value = body.get(name)
    if not isinstance(value, dict):
        raise invalid(f"{name} must be a JSON object.")
    return value


def row_json(outcome: Outcome) -> dict[str, Any]:
    """The `UpdateRowResult` shape: the version of the row as written, or what it was before."""
    body: dict[str, Any] = {
        "usage": {
            "readUnitsConsumed": outcome.read_units,
            "writeUnitsConsumed": outcome.write_units,
        }
    }
    if outcome.row is not None:
        body["version"] = etag_of(outcome.row)
        body["existingVersion"] = None
        body["existingValue"] = None
    if outcome.previous is not None:
        body["existingVersion"] = etag_of(outcome.previous)
        body["existingValue"] = outcome.previous.value
    return body


def get_json(outcome: Outcome) -> dict[str, Any]:
    """The `Row` shape. An absent row answers with no value, not with an error."""
    usage = {"readUnitsConsumed": outcome.read_units, "writeUnitsConsumed": 0}
    body: dict[str, Any] = {"usage": usage}
    if outcome.row is not None:
        body["value"] = outcome.row.value
        body["timeOfExpiration"] = iso(outcome.row.expires_at)
    return body
