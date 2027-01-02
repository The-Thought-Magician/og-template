"""Tables, indexes, work requests and configuration of Oracle NoSQL, in the SDK's JSON shapes.

A table is made from its DDL, which is read to a tree and checked before anything is stored. Each
change to a table is a work request, finished at once here, so the cloud's "poll until done" loop
finishes on its first look. Replicas, key-managed encryption and the hosted environment need more
than one machine, so those calls are refused with a plain sentence.
"""

import fnmatch
import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy import text as sql_text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud import secret_store
from app.cloud.auth import server_secret
from app.cloud.call import Call, Refused
from app.cloud.data import oracle_shape as shape
from app.cloud.data.oracle_parse import parse
from app.cloud.data.oracle_rows import NOT_FOUND, columns_of, find_table, lock_table
from app.cloud.data.oracle_shape import check_value, invalid
from app.cloud.data.oracle_sql import (
    AlterTable,
    ColumnDef,
    CreateTable,
    SqlError,
)
from app.cloud.data.settings_oracle import NosqlSettings
from app.cloud.data.tables_oracle import NosqlIndex, NosqlTable, NosqlWorkRequest

TABLE_PAGE_CLOUD = "oracle-nosql-tables"
WORK_PAGE_CLOUD = "oracle-nosql-work"
# Held while tables are made, moved or counted, so two writers cannot both take the last name or
# slot.
TABLE_SET_LOCK = "oracle-nosql-table-set"
# Not confirmed: the most indexes one table may have. Ours, so that index lists stay short.
INDEX_LIMIT = 100
# The longest list pattern, and the rows one batch of a list reads from Postgres.
PATTERN_LIMIT = 256
BATCH = 200
# Types a primary key column may have, as the DDL names them.
KEY_TYPES = frozenset(
    {"INTEGER", "LONG", "NUMBER", "FLOAT", "DOUBLE", "STRING", "BOOLEAN", "TIMESTAMP", "ENUM",
     "BINARY", "FIXED_BINARY"}
)  # fmt: skip
NOT_BUILT = {
    "replicas": "Replicas in other regions need more than one machine, and this server has one.",
    "kms": "Keys from the cloud's key service are not built; this server keeps data itself.",
    "hosted": "The hosted environment is not built; this server runs as multi-tenancy only.",
}


@dataclass(frozen=True)
class Who:
    """The caller of a table call: its call, the table-name prefix of its key, and the settings."""

    call: Call
    prefix: str | None
    settings: NosqlSettings

    @property
    def session(self) -> AsyncSession:
        return self.call.session

    def may_use(self, name: str) -> bool:
        return self.prefix is not None and name.startswith(self.prefix)


def reply(call: Call, body: Any, extra: dict[str, str] | None = None) -> Response:
    headers = {"opc-request-id": call.request.request_id, **(extra or {})}
    text = "" if body is None else json.dumps(body)
    return Response(text, 200, headers=headers, media_type="application/json")


def new_id(kind: str) -> str:
    return f"ocid1.{kind}.oc1..{secrets.token_hex(16)}"


async def _work(
    session: AsyncSession,
    compartment: str,
    operation: str,
    action: str,
    table: NosqlTable,
    now: datetime,
) -> str:
    """Records a change that finished at once, with the table it touched, and returns its id.
    The table's name is kept in the record, so that a key sees only the work of its own tables."""
    work = NosqlWorkRequest(
        id=new_id("nosqlworkrequest"),
        compartment_id=compartment,
        operation=operation,
        status="SUCCEEDED",
        resources=[
            {
                "entityType": "table",
                "actionType": action,
                "identifier": table.id,
                "entityUri": f"/tables/{table.id}",
                "tableName": table.name,
            }
        ],
        finished_at=now,
    )
    session.add(work)
    await session.flush()
    return work.id


def _work_visible(who: Who, work: NosqlWorkRequest) -> bool:
    first = work.resources[0] if work.resources else {}
    name = first.get("tableName") if isinstance(first, dict) else None
    return isinstance(name, str) and who.may_use(name)


def _open_page(who: Who, token: str, cloud: str, compartment: str, pattern: str | None) -> str:
    digest = secret_store.digest(compartment, pattern)
    try:
        position = secret_store.open_page(server_secret(who.call.settings), token, cloud, digest)
    except secret_store.PageError:
        raise invalid("The page token is not valid for this list.") from None
    return str(position.get("after", ""))


def _seal_page(who: Who, after: str, cloud: str, compartment: str, pattern: str | None) -> str:
    digest = secret_store.digest(compartment, pattern)
    return secret_store.seal_page(server_secret(who.call.settings), cloud, digest, {"after": after})


async def _serialize(session: AsyncSession, key: str) -> None:
    """Holds a lock named by `key` until the transaction ends, so writers of one name run in
    turn."""
    await session.execute(sql_text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key})


async def _take(
    session: AsyncSession,
    query: Callable[[str], Any],
    key: Any,
    after: str,
    limit: int,
    keep: Callable[[Any], bool],
) -> tuple[list[Any], bool]:
    """Walks the rows after `after` in key order, a batch at a time, and keeps those `keep` allows.
    Returns up to `limit` of them, and whether more kept rows follow."""
    found: list[Any] = []
    cursor = after
    while True:
        batch = (await session.scalars(query(cursor).order_by(key).limit(BATCH))).all()
        for row in batch:
            if not keep(row):
                continue
            if len(found) == limit:
                return found, True
            found.append(row)
        if len(batch) < BATCH:
            return found, False
        cursor = getattr(batch[-1], key.key)


def _statement(text: str) -> Any:
    try:
        return parse(text)
    except SqlError as error:
        raise invalid(str(error)) from None


def _schema(statement: CreateTable) -> dict[str, Any]:
    names = [column.name for column in statement.columns]
    if len(set(names)) != len(names):
        raise invalid("A column name is written twice.")
    columns = {column.name: column for column in statement.columns}
    for name in statement.primary:
        if name not in columns:
            raise invalid(f"The primary key names {name}, which is not a column.")
        column = columns[name]
        if column.type.name not in KEY_TYPES:
            raise invalid(f"The column {name} cannot be a key column of its type.")
    # A key column is never null, whatever the DDL says, or two null keys would be one row.
    kept = [
        replace(c, nullable=False) if c.name in statement.primary else c for c in statement.columns
    ]
    _defaults_checked(kept)
    return {
        "columns": [shape.stored_column(column) for column in kept],
        "primary": list(statement.primary),
        "shard": list(statement.shard),
        "ttl_days": shape.days_of(statement.ttl_days),
    }


def _defaults_checked(columns: list[ColumnDef]) -> None:
    """A column's default must be a value of its own type, or a row would hold a wrong one."""
    for column in columns:
        if column.has_default:
            check_value(column.type, column.default, nullable=column.nullable)


def _limits(body: dict[str, Any]) -> dict[str, Any]:
    """Stored and shown as given. They are not enforced: this server does not throttle."""
    limits = body.get("tableLimits") or {}
    if not isinstance(limits, dict):
        raise invalid("tableLimits must be a JSON object.")
    out: dict[str, Any] = {}
    for name, low, high in (("maxReadUnits", 0, 10**9), ("maxWriteUnits", 0, 10**9),
                            ("maxStorageInGBs", 0, 10**6)):  # fmt: skip
        value = limits.get(name)
        if value is not None:
            out[name] = shape.whole_of({name: value}, name, low, high)
    mode = limits.get("capacityMode")
    if mode is not None:
        if mode not in ("PROVISIONED", "ON_DEMAND"):
            raise invalid("capacityMode must be PROVISIONED or ON_DEMAND.")
        out["capacityMode"] = mode
    return out


async def _count(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count()).select_from(NosqlTable)) or 0)


async def create_table(who: Who, body: dict[str, Any], now: datetime) -> Response:
    if body.get("isAutoReclaimable"):
        raise Refused("OperationNotSupported", "Auto-reclaim of tables is not built.", 400)
    name = (shape.text_of(body, "name") or "").lower()
    compartment = shape.text_of(body, "compartmentId") or ""
    ddl = shape.text_of(body, "ddlStatement") or ""
    if not who.may_use(name):
        raise NOT_FOUND
    statement = _statement(ddl)
    if not isinstance(statement, CreateTable) or statement.name != name:
        raise invalid("ddlStatement must be a CREATE TABLE for the table name given.")
    await _serialize(who.session, TABLE_SET_LOCK)
    existing = await who.session.scalar(
        select(NosqlTable).where(NosqlTable.compartment_id == compartment, NosqlTable.name == name)
    )
    if existing is not None:
        if statement.if_not_exists:
            return reply(who.call, {}, extra={})
        raise Refused("TableExists", "A table with that name already exists.", 409)
    if await _count(who.session) >= who.settings.oracle_nosql_max_tables:
        raise Refused("LimitExceeded", "This machine keeps no more tables; remove one first.", 400)
    table = NosqlTable(
        id=new_id("nosqltable"),
        compartment_id=compartment,
        name=name,
        ddl=ddl,
        schema=_schema(statement),
        limits=_limits(body),
        freeform_tags=shape.tags_of(body.get("freeformTags"), defined=False),
        defined_tags=shape.tags_of(body.get("definedTags"), defined=True),
    )
    who.session.add(table)
    await who.session.flush()
    work = await _work(who.session, compartment, "CREATE_TABLE", "CREATED", table, now)
    return reply(who.call, {}, extra={"opc-work-request-id": work})


async def get_table(who: Who, name: str, compartment: str | None) -> Response:
    table = await find_table(who.session, name.lower(), compartment)
    _guard(who, table)
    return reply(who.call, shape.table_json(table, with_schema=True))


def _guard(who: Who, table: NosqlTable) -> None:
    if not who.may_use(table.name):
        raise NOT_FOUND


async def list_tables(
    who: Who, compartment: str | None, pattern: str | None, limit: int, page: str | None
) -> Response:
    if compartment is None:
        raise invalid("compartmentId is required.")
    if pattern is not None and len(pattern) > PATTERN_LIMIT:
        raise invalid(f"The name pattern is longer than {PATTERN_LIMIT} characters.")
    after = _open_page(who, page, TABLE_PAGE_CLOUD, compartment, pattern) if page else ""

    def from_cursor(cursor: str) -> Any:
        return select(NosqlTable).where(
            NosqlTable.compartment_id == compartment, NosqlTable.name > cursor
        )

    def keep(table: NosqlTable) -> bool:
        return who.may_use(table.name) and (
            pattern is None or fnmatch.fnmatchcase(table.name, pattern)
        )

    chunk, more = await _take(who.session, from_cursor, NosqlTable.name, after, limit, keep)
    token = (
        _seal_page(who, chunk[-1].name, TABLE_PAGE_CLOUD, compartment, pattern) if more else None
    )
    body = {
        "items": [shape.table_json(t, with_schema=False) for t in chunk],
        "maxAutoReclaimableTables": 0,
        "autoReclaimableTables": 0,
        "onDemandCapacityTables": 0,
        "maxOnDemandCapacityTables": 0,
        "availableReplicationRegions": [],
    }
    return reply(who.call, body, extra={"opc-next-page": token} if token else None)


async def update_table(
    who: Who, name: str, body: dict[str, Any], now: datetime, if_match: str | None
) -> Response:
    """UpdateTableDetails: an ALTER TABLE statement, and the tags. Dropping a key column is
    refused."""
    table = await lock_table(
        who.session, await find_table(who.session, name.lower(), body.get("compartmentId"))
    )
    _guard(who, table)
    if if_match is not None and if_match != shape.etag_of(table):
        raise Refused("PreconditionFailed", "The table changed since it was read.", 412)
    ddl = shape.text_of(body, "ddlStatement", required=False)
    if ddl:
        statement = _statement(ddl)
        if not isinstance(statement, AlterTable) or statement.name != table.name:
            raise invalid("ddlStatement must be an ALTER TABLE for this table.")
        _alter(table, statement, await _indexed_columns(who.session, table))
    if body.get("tableLimits") is not None:
        table.limits = _limits(body)
    if body.get("freeformTags") is not None:
        table.freeform_tags = shape.tags_of(body["freeformTags"], defined=False)
    if body.get("definedTags") is not None:
        table.defined_tags = shape.tags_of(body["definedTags"], defined=True)
    table.updated_at = now
    work = await _work(who.session, table.compartment_id, "UPDATE_TABLE", "UPDATED", table, now)
    return reply(who.call, {}, extra={"opc-work-request-id": work})


async def _indexed_columns(session: AsyncSession, table: NosqlTable) -> set[str]:
    found = (await session.scalars(select(NosqlIndex).where(NosqlIndex.table_id == table.id))).all()
    return {
        str(key.get("columnName")) for index in found for key in index.keys if isinstance(key, dict)
    }


def _alter(table: NosqlTable, statement: AlterTable, indexed: set[str]) -> None:
    """Adds and drops columns of the stored schema. Not confirmed: how the cloud treats existing
    rows when a column is added, so a new column reads as its default or null. Not confirmed
    either: that a column under an index cannot be dropped, which is refused here so the index
    never names a column that is gone."""
    schema = dict(table.schema)
    columns = list(schema.get("columns", []))
    keys = set(schema.get("primary", []))
    for name in statement.drop:
        if name in keys:
            raise invalid("A primary key column cannot be dropped.")
        if name in indexed:
            raise invalid(f"The column {name} is under an index; drop the index first.")
        if name not in {c["name"] for c in columns}:
            raise invalid(f"The table has no column named {name}.")
        columns = [c for c in columns if c["name"] != name]
    for column in statement.add:
        if column.name in {c["name"] for c in columns}:
            raise invalid(f"The column {column.name} already exists.")
    _defaults_checked(list(statement.add))
    for column in statement.add:
        columns.append(shape.stored_column(column))
    if statement.ttl_days is not None:
        schema["ttl_days"] = shape.days_of(statement.ttl_days)
    schema["columns"] = columns
    table.schema = schema


async def delete_table(
    who: Who, name: str, compartment: str | None, if_exists: bool, now: datetime
) -> Response:
    try:
        table = await find_table(who.session, name.lower(), compartment)
    except Refused:
        if if_exists:
            return reply(who.call, {})
        raise
    _guard(who, table)
    table = await lock_table(who.session, table)
    await who.session.delete(table)
    await who.session.flush()
    work = await _work(who.session, table.compartment_id, "DELETE_TABLE", "DELETED", table, now)
    return reply(who.call, {}, extra={"opc-work-request-id": work})


async def change_compartment(who: Who, name: str, body: dict[str, Any], now: datetime) -> Response:
    table = await lock_table(
        who.session, await find_table(who.session, name.lower(), body.get("fromCompartmentId"))
    )
    _guard(who, table)
    target = shape.text_of(body, "toCompartmentId") or ""
    await _serialize(who.session, TABLE_SET_LOCK)
    clash = await who.session.scalar(
        select(NosqlTable).where(NosqlTable.compartment_id == target, NosqlTable.name == table.name)
    )
    if clash is not None:
        raise Refused("TableExists", "A table with that name already exists there.", 409)
    table.compartment_id = target
    table.updated_at = now
    return reply(who.call, {})


async def create_index(who: Who, name: str, body: dict[str, Any], now: datetime) -> Response:
    table = await lock_table(
        who.session, await find_table(who.session, name.lower(), body.get("compartmentId"))
    )
    _guard(who, table)
    index_name = (shape.text_of(body, "name") or "").lower()
    keys = body.get("keys")
    if not isinstance(keys, list) or not keys:
        raise invalid("keys must list at least one column.")
    columns = columns_of(table)
    for key in keys:
        if not isinstance(key, dict) or not isinstance(key.get("columnName"), str):
            raise invalid("Each index key must name a column of the table.")
        if key["columnName"] not in columns:
            raise invalid("Each index key must name a column of the table.")
    existing = await who.session.scalar(
        select(NosqlIndex).where(NosqlIndex.table_id == table.id, NosqlIndex.name == index_name)
    )
    if existing is not None:
        if body.get("isIfNotExists"):
            return reply(who.call, {})
        raise Refused("IndexExists", "An index with that name already exists.", 409)
    count = await who.session.scalar(
        select(func.count()).select_from(NosqlIndex).where(NosqlIndex.table_id == table.id)
    )
    if int(count or 0) >= INDEX_LIMIT:
        raise Refused("LimitExceeded", f"A table keeps at most {INDEX_LIMIT} indexes here.", 400)
    who.session.add(NosqlIndex(table_id=table.id, name=index_name, keys=shape.plain_json(keys)))
    await who.session.flush()
    work = await _work(who.session, table.compartment_id, "UPDATE_TABLE", "UPDATED", table, now)
    return reply(who.call, {}, extra={"opc-work-request-id": work})


async def _index(who: Who, table: NosqlTable, index_name: str) -> NosqlIndex:
    index = await who.session.scalar(
        select(NosqlIndex).where(
            NosqlIndex.table_id == table.id, NosqlIndex.name == index_name.lower()
        )
    )
    if index is None:
        raise Refused("IndexNotFound", "The index does not exist.", 404)
    return index


async def get_index(
    who: Who, table_name: str, index_name: str, compartment: str | None
) -> Response:
    table = await find_table(who.session, table_name.lower(), compartment)
    _guard(who, table)
    return reply(who.call, shape.index_json(await _index(who, table, index_name), table))


async def list_indexes(who: Who, table_name: str, compartment: str | None) -> Response:
    table = await find_table(who.session, table_name.lower(), compartment)
    _guard(who, table)
    found = (
        await who.session.scalars(select(NosqlIndex).where(NosqlIndex.table_id == table.id))
    ).all()
    items = [shape.index_json(index, table) for index in found]
    return reply(who.call, {"items": items})


async def delete_index(
    who: Who,
    table_name: str,
    index_name: str,
    compartment: str | None,
    if_exists: bool,
    now: datetime,
) -> Response:
    table = await lock_table(
        who.session, await find_table(who.session, table_name.lower(), compartment)
    )
    _guard(who, table)
    try:
        index = await _index(who, table, index_name)
    except Refused:
        if if_exists:
            return reply(who.call, {})
        raise
    await who.session.delete(index)
    await who.session.flush()
    work = await _work(who.session, table.compartment_id, "UPDATE_TABLE", "UPDATED", table, now)
    return reply(who.call, {}, extra={"opc-work-request-id": work})


async def _work_of(who: Who, work_id: str) -> NosqlWorkRequest:
    work = await who.session.get(NosqlWorkRequest, work_id)
    # Work of a table this key may not use is reported as absent, as an unknown id is.
    if work is None or not _work_visible(who, work):
        raise Refused("NotAuthorizedOrNotFound", "The work request does not exist.", 404)
    return work


async def get_work(who: Who, work_id: str) -> Response:
    return reply(who.call, shape.work_json(await _work_of(who, work_id)))


async def list_work(who: Who, compartment: str | None, limit: int, page: str | None) -> Response:
    """Work requests of the compartment that this key may see, a page at a time."""
    if compartment is None:
        raise invalid("compartmentId is required.")
    after = _open_page(who, page, WORK_PAGE_CLOUD, compartment, None) if page else ""

    def from_cursor(cursor: str) -> Any:
        return select(NosqlWorkRequest).where(
            NosqlWorkRequest.compartment_id == compartment, NosqlWorkRequest.id > cursor
        )

    chunk, more = await _take(
        who.session, from_cursor, NosqlWorkRequest.id, after, limit, lambda w: _work_visible(who, w)
    )
    token = _seal_page(who, chunk[-1].id, WORK_PAGE_CLOUD, compartment, None) if more else None
    extra = {"opc-next-page": token} if token else None
    return reply(who.call, {"items": [shape.work_json(w) for w in chunk]}, extra=extra)


async def work_errors(who: Who, work_id: str) -> Response:
    work = await _work_of(who, work_id)
    return reply(who.call, {"items": work.errors})


async def work_logs(who: Who, work_id: str) -> Response:
    work = await _work_of(who, work_id)
    return reply(who.call, {"items": work.logs})


async def delete_work(who: Who, work_id: str) -> Response:
    work = await _work_of(who, work_id)
    await who.session.delete(work)
    await who.session.flush()
    return reply(who.call, {})


def refuse_not_built(kind: str) -> Refused:
    return Refused("OperationNotSupported", NOT_BUILT[kind], 400)


def configuration() -> dict[str, str]:
    """This server is the multi-tenancy environment, and nothing else."""
    return {"environment": "MULTI_TENANCY"}


def configuration_update(body: dict[str, Any]) -> dict[str, str]:
    if body.get("environment") != "MULTI_TENANCY":
        raise refuse_not_built("hosted")
    if body.get("kmsKey") is not None:
        raise refuse_not_built("kms")
    return configuration()


def usage_list() -> dict[str, Any]:
    """Usage is metered by the cloud, whose meter rules are not confirmed. No usage is kept here."""
    return {"items": []}
