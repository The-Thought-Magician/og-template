"""Row calls of the Borneo protocol: get, put (four forms), delete (two forms), write multiple, and
multi-delete. Each one is checked and written by the same functions as the JSON API, so a row is
the same whichever client wrote it. Values cross as NSON and are typed by the table's columns.
"""

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.data import oracle_rows as rows
from app.cloud.data import oracle_tables as tables
from app.cloud.data.oracle_borneo_codes import (
    ILLEGAL_ARGUMENT,
    OP_DELETE,
    OP_DELETE_IF_VERSION,
    OP_PUT,
    OP_PUT_IF_ABSENT,
    OP_PUT_IF_PRESENT,
    OP_PUT_IF_VERSION,
    BorneoError,
    Frame,
    token_text,
)
from app.cloud.data.oracle_borneo_values import row_to_nson, to_json
from app.cloud.data.oracle_nson import Long
from app.cloud.data.oracle_shape import check_value, etag_of
from app.cloud.data.oracle_sql import TypeSpec
from app.cloud.data.tables_oracle import NosqlRow, NosqlTable

PUT_OPTIONS = {OP_PUT_IF_ABSENT: "IF_ABSENT", OP_PUT_IF_PRESENT: "IF_PRESENT"}
PUT_CODES = frozenset({OP_PUT, OP_PUT_IF_ABSENT, OP_PUT_IF_PRESENT, OP_PUT_IF_VERSION})
DELETE_CODES = frozenset({OP_DELETE, OP_DELETE_IF_VERSION})
# Not confirmed: the cloud's limit on a write batch. This machine keeps it at the SDK's own number.
BATCH_LIMIT = 50
BATCH_ERROR = 7  # the client's number for BATCH_OP_NUMBER_LIMIT_EXCEEDED
# Rows one multi-delete call reads before it answers with a continuation key. The client loops.
SCAN_ROWS = 2000
DELETE_ROWS = 1000


class _Aborted(Exception):
    """A write batch stopped at an operation that was marked to abort the batch."""

    def __init__(self, index: int, result: dict[str, Any]) -> None:
        super().__init__(index)
        self.index = index
        self.result = result


def _unsupported(sentence: str) -> Refused:
    return Refused("OperationNotSupported", sentence, 400)


async def _table(frame: Frame) -> NosqlTable:
    table = await rows.find_table(frame.session, frame.table_name(), frame.compartment)
    tables._guard(frame.who, table)
    return table


def _types(table: NosqlTable) -> dict[str, TypeSpec]:
    return {name: column.type for name, column in rows.columns_of(table).items()}


def _ms(when: Any) -> Long:
    return Long(int(when.timestamp() * 1000))


def _version(raw: Any, *, required: bool) -> str | None:
    """The row version the client sends back, as the etag the JSON API gives. Not text: refused."""
    if raw is None:
        if required:
            raise BorneoError(ILLEGAL_ARGUMENT, "A conditional call needs the row's version.")
        return None
    if not isinstance(raw, bytes | bytearray):
        raise BorneoError(ILLEGAL_ARGUMENT, "A row version is not bytes.")
    try:
        return bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
        raise BorneoError(
            ILLEGAL_ARGUMENT, "A row version is not a version of this machine."
        ) from None


def _ttl(raw: Any) -> int | None:
    """The client writes the time to live as text: a count and DAYS or HOURS."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise BorneoError(ILLEGAL_ARGUMENT, "The time to live is not text.")
    count, _, unit = raw.partition(" ")
    # Plain ASCII digits only, and a short count, so that the number always reads as an int.
    if unit == "DAYS" and count.isascii() and count.isdigit() and len(count) <= 9:
        return int(count)
    if unit == "HOURS":
        raise _unsupported("A time to live in hours is not built; use days.")
    raise BorneoError(ILLEGAL_ARGUMENT, "The time to live is not a count of days or hours.")


def _consumed(outcome: rows.Outcome) -> dict[str, int]:
    return {
        "ru": outcome.read_units,
        "rk": outcome.read_units,
        "wu": outcome.write_units,
        "wk": outcome.write_units,
    }


def _row(row: NosqlRow, types: dict[str, TypeSpec]) -> dict[str, Any]:
    body: dict[str, Any] = {
        "ct": _ms(row.updated_at),
        "md": _ms(row.updated_at),
        "rv": etag_of(row).encode(),
        "l": row_to_nson(row.value, types),
    }
    if row.expires_at is not None:
        body["xp"] = _ms(row.expires_at)
    return body


def _return_info(previous: NosqlRow, types: dict[str, TypeSpec]) -> dict[str, Any]:
    return {
        "ct": _ms(previous.updated_at),
        "em": _ms(previous.updated_at),
        "ev": etag_of(previous).encode(),
        "el": row_to_nson(previous.value, types),
    }


def _key(table: NosqlTable, raw: Any) -> dict[str, Any]:
    """A whole primary key, as the JSON shape the store compares. Each column is checked."""
    if not isinstance(raw, dict):
        raise BorneoError(ILLEGAL_ARGUMENT, "The key must be a map of column names to values.")
    columns = rows.columns_of(table)
    if set(raw) - set(columns):
        raise BorneoError(ILLEGAL_ARGUMENT, "The key names a column the table does not have.")
    return {
        name: check_value(columns[name].type, to_json(value), nullable=False)
        for name, value in raw.items()
    }


async def _write_put(frame: Frame, table: NosqlTable, payload: dict[str, Any]) -> rows.Outcome:
    value = payload.get("l")
    if not isinstance(value, dict):
        raise BorneoError(ILLEGAL_ARGUMENT, "A put needs a value map.")
    if payload.get("ec") is True:
        raise _unsupported("An exact match put is not built; use a version or an option.")
    if payload.get("ut") is True:
        raise _unsupported("Changing only the time to live of a row is not built.")
    body: dict[str, Any] = {
        "value": to_json(value),
        "option": PUT_OPTIONS.get(frame.op),
        "ttl": _ttl(payload.get("tt")),
    }
    if payload.get("ic"):
        body["identityCacheSize"] = payload["ic"]
    if_match = _version(payload.get("rv"), required=frame.op == OP_PUT_IF_VERSION)
    return await rows.put(frame.session, table, body, frame.now, if_match)


async def _write_delete(frame: Frame, table: NosqlTable, payload: dict[str, Any]) -> rows.Outcome:
    key = _key(table, payload.get("k"))
    if_match = _version(payload.get("rv"), required=frame.op == OP_DELETE_IF_VERSION)
    return await rows.delete(frame.session, table, key, frame.now, if_match)


def _reply_for(
    outcome: rows.Outcome, payload: dict[str, Any], types: dict[str, TypeSpec]
) -> dict[str, Any]:
    """The part of a put or delete reply that the client reads: the version or success, and the
    existing row when the call asked for it."""
    body: dict[str, Any] = {}
    if outcome.row is not None:
        body["rv"] = etag_of(outcome.row).encode()
    if payload.get("rr") is True and outcome.previous is not None:
        body["ri"] = _return_info(outcome.previous, types)
    return body


async def get(frame: Frame) -> dict[str, Any]:
    table = await _table(frame)
    key = _key(table, frame.payload.get("k"))
    outcome = await rows.get(frame.session, table, key, frame.now)
    body: dict[str, Any] = {"c": _consumed(outcome)}
    if outcome.row is not None:
        body["r"] = _row(outcome.row, _types(table))
    return body


async def put(frame: Frame) -> dict[str, Any]:
    table = await _table(frame)
    outcome = await _write_put(frame, table, frame.payload)
    return {"c": _consumed(outcome)} | _reply_for(outcome, frame.payload, _types(table))


async def delete(frame: Frame) -> dict[str, Any]:
    table = await _table(frame)
    outcome = await _write_delete(frame, table, frame.payload)
    body = {"c": _consumed(outcome), "ss": outcome.ok}
    return body | _reply_for(outcome, frame.payload, _types(table))


async def _entry(frame: Frame, entry: Any) -> tuple[dict[str, Any], bool]:
    """One operation of a write batch, with the table it names (or the header's table)."""
    if not isinstance(entry, dict):
        raise BorneoError(ILLEGAL_ARGUMENT, "A batch operation is not a map.")
    name = entry.get("n", frame.table)
    if not isinstance(name, str):
        raise BorneoError(ILLEGAL_ARGUMENT, "A batch operation names no table.")
    table = await rows.find_table(frame.session, name.lower(), frame.compartment)
    tables._guard(frame.who, table)
    code = entry.get("o")
    if code in PUT_CODES:
        outcome = await _write_put(_entry_frame(frame, code), table, entry)
    elif code in DELETE_CODES:
        outcome = await _write_delete(_entry_frame(frame, code), table, entry)
    else:
        raise BorneoError(
            ILLEGAL_ARGUMENT, "A batch operation has an operation code that is not a write."
        )
    result = {"ss": outcome.ok} | _reply_for(outcome, entry, _types(table))
    return result, outcome.ok


def _entry_frame(frame: Frame, code: Any) -> Frame:
    return Frame(frame.who, code, frame.table, frame.compartment, frame.payload)


async def write_multiple(frame: Frame) -> dict[str, Any]:
    """Several writes in one call. They all happen or none does, and an operation marked to abort
    the batch undoes the others and names itself in the reply."""
    entries = frame.payload.get("os")
    if not isinstance(entries, list):
        raise BorneoError(ILLEGAL_ARGUMENT, "The operations list is missing.")
    if frame.payload.get("no") != len(entries):
        raise BorneoError(ILLEGAL_ARGUMENT, "The operation count does not match the list.")
    if len(entries) > BATCH_LIMIT:
        raise BorneoError(BATCH_ERROR, f"A write batch holds at most {BATCH_LIMIT} operations.")
    results: list[dict[str, Any]] = []
    try:
        async with frame.session.begin_nested():
            for index, entry in enumerate(entries):
                result, ok = await _entry(frame, entry)
                results.append(result)
                if not ok and isinstance(entry, dict) and entry.get("a") is True:
                    raise _Aborted(index, result)
    except _Aborted as aborted:
        return {"wf": {"wi": aborted.index, "wr": aborted.result}}
    return {"ws": results}


def _bound(raw: Any, column: TypeSpec) -> tuple[Any, bool] | None:
    """A range end: its value as the JSON shape, and whether the end itself is included."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or "l" not in raw:
        raise BorneoError(ILLEGAL_ARGUMENT, "A range end needs a value.")
    value = check_value(column, to_json(raw["l"]), nullable=False)
    return value, raw.get("in") is not False


def _in_range(part: Any, low: tuple[Any, bool] | None, high: tuple[Any, bool] | None) -> bool:
    """Whether a key part lies between the range ends. Both sides hold the column's own type."""
    if low is not None and (part < low[0] or (part == low[0] and not low[1])):
        return False
    if high is not None and (part > high[0] or (part == high[0] and not high[1])):
        return False
    return True


async def multi_delete(frame: Frame) -> dict[str, Any]:
    """Deletes the rows that share a partial key, and a range on the column after it. It deletes
    a batch and answers with a continuation key while rows may remain; the client calls again."""
    # Locked first, so the key columns and the rows read here are the ones the table has now.
    table = await rows.lock_table(frame.session, await _table(frame))
    primary = list(table.schema.get("primary", []))
    columns = rows.columns_of(table)
    key = frame.payload.get("k")
    if not isinstance(key, dict) or not key or len(key) >= len(primary):
        raise BorneoError(
            ILLEGAL_ARGUMENT, "A multi-delete key holds the first columns of the key."
        )
    if set(key) != set(primary[: len(key)]):
        raise BorneoError(
            ILLEGAL_ARGUMENT, "A multi-delete key holds the first columns of the key."
        )
    prefix = [
        check_value(columns[name].type, to_json(key[name]), nullable=False)
        for name in primary[: len(key)]
    ]
    after_name = primary[len(key)]
    range_spec = frame.payload.get("rg")
    low = high = None
    if range_spec is not None:
        if not isinstance(range_spec, dict) or range_spec.get("rp") != after_name:
            raise BorneoError(ILLEGAL_ARGUMENT, "The range must use the column after the key.")
        low = _bound(range_spec.get("s"), columns[after_name].type)
        high = _bound(range_spec.get("e"), columns[after_name].type)
    token = frame.payload.get("ck")
    session: AsyncSession = frame.session
    scan = select(NosqlRow).where(NosqlRow.table_id == table.id).order_by(NosqlRow.pkey)
    if isinstance(token, bytes | bytearray):
        scan = scan.where(NosqlRow.pkey > token_text(token))
    batch = list((await session.scalars(scan.limit(SCAN_ROWS + 1))).all())
    more = len(batch) > SCAN_ROWS
    deleted = 0
    done: str | None = None
    for row in batch[:SCAN_ROWS]:
        parts = json.loads(row.pkey)
        if parts[: len(prefix)] == prefix and _in_range(parts[len(prefix)], low, high):
            if deleted >= DELETE_ROWS:
                more = True
                break
            await session.delete(row)
            deleted += 1
        done = row.pkey
    body: dict[str, Any] = {"nd": deleted}
    if more and done is not None:
        # The token is the last row this call has looked at, so the next call starts after it.
        body["ck"] = done.encode("utf-8")
    await session.flush()
    return body
