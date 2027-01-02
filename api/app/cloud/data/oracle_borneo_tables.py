"""Table calls of the Borneo protocol: get table, get indexes, usage, list tables, and the table
request, which carries one DDL statement. Each change goes through the same functions as the JSON
API, so a table made by either client is the same table. The answers use the client's field names.
"""

import json
from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.data import oracle_rows as rows
from app.cloud.data import oracle_shape as shape
from app.cloud.data import oracle_tables as tables
from app.cloud.data.oracle_borneo_codes import (
    ILLEGAL_ARGUMENT,
    OPERATION_NOT_SUPPORTED,
    BorneoError,
    Frame,
)
from app.cloud.data.oracle_parse import parse
from app.cloud.data.oracle_sql import (
    AlterTable,
    CreateIndex,
    CreateTable,
    DropIndex,
    DropTable,
    SqlError,
    type_text,
)
from app.cloud.data.tables_oracle import NosqlIndex, NosqlTable

STATES = {"ACTIVE": 0, "CREATING": 1, "DELETED": 2, "DELETING": 3, "UPDATING": 4}
DROPPED = 2
CAPACITY = {"PROVISIONED": 1, "ON_DEMAND": 2}
CAPACITY_NAMES = {1: "PROVISIONED", 2: "ON_DEMAND"}
# Not confirmed: the page size of a list of tables when the client names none. The page of this
# machine is the largest size, and a smaller one is used when the settings give a smaller page.
DEFAULT_LIST = 100


async def _table(frame: Frame) -> NosqlTable:
    table = await rows.find_table(frame.session, frame.table_name(), frame.compartment)
    tables._guard(frame.who, table)
    return table


def _table_result(table: NosqlTable, state: int | None = None) -> dict[str, Any]:
    """The table result of the client: its names, state, schema text, limits and tags."""
    body = shape.table_json(table, with_schema=True)
    limits = body.get("tableLimits") or {}
    return {
        "cc": table.compartment_id,
        "to": table.id,
        "n": table.name,
        "as": STATES.get(table.lifecycle_state, 0) if state is None else state,
        "ac": json.dumps(body.get("schema"), sort_keys=True),
        "td": table.ddl,
        "et": shape.etag_of(table),
        "sf": body.get("schemaState") == "FROZEN",
        "it": True,
        "lm": {
            "ru": int(limits.get("maxReadUnits") or 0),
            "wu": int(limits.get("maxWriteUnits") or 0),
            "sg": int(limits.get("maxStorageInGBs") or 0),
            "mo": CAPACITY.get(limits.get("capacityMode") or "", 1),
        },
        "ff": json.dumps(body.get("freeformTags") or {}, sort_keys=True),
        "dt": json.dumps(body.get("definedTags") or {}, sort_keys=True),
    }


async def get_table(frame: Frame) -> dict[str, Any]:
    return _table_result(await _table(frame))


async def get_indexes(frame: Frame) -> dict[str, Any]:
    """The indexes of a table, or the one the payload names. Each field is a path and a type."""
    table = await _table(frame)
    wanted = frame.payload.get("m")
    found = (
        await frame.session.scalars(
            select(NosqlIndex).where(NosqlIndex.table_id == table.id).order_by(NosqlIndex.name)
        )
    ).all()
    if wanted is not None:
        found = [index for index in found if index.name == wanted]
        if not found:
            raise Refused("IndexNotFound", "There is no index of that name on the table.", 404)
    return {"ix": [_index_info(index) for index in found]}


def _index_info(index: NosqlIndex) -> dict[str, Any]:
    fields = []
    for key in index.keys:
        path = str(key.get("columnName", "")) + str(key.get("jsonPath") or "")
        fields.append({"pt": path, "y": str(key.get("jsonFieldType") or "")})
    return {"m": index.name, "f": fields}


async def table_usage(frame: Frame) -> dict[str, Any]:
    """Usage is metered by the cloud, whose meter rules are not confirmed, so no record is kept.
    The answer is the table's name with no records, as the JSON API gives."""
    table = await _table(frame)
    return {"n": table.name, "li": -1, "tu": []}


async def list_tables(frame: Frame) -> dict[str, Any]:
    """Table names of the compartment, from the start index the client gives, in its page size."""
    compartment = frame.need_compartment()
    start = frame.payload.get("ls", 0)
    if not isinstance(start, int) or start < 0:
        raise BorneoError(ILLEGAL_ARGUMENT, "The start index is not a whole number.")
    page = frame.who.settings.oracle_nosql_page_limit
    # The Borneo client sends 0 when the caller names no size, and 0 means the default page.
    size = frame.payload.get("lx") or min(DEFAULT_LIST, page)
    if not isinstance(size, int) or not 1 <= size <= page:
        raise BorneoError(ILLEGAL_ARGUMENT, "The list size is out of range for this machine.")
    prefix = frame.who.prefix
    names: list[str] = []
    if prefix is not None:
        # The key's prefix is matched in the database, and only one page is read.
        names = list(
            (
                await frame.session.scalars(
                    select(NosqlTable.name)
                    .where(
                        NosqlTable.compartment_id == compartment,
                        NosqlTable.name.startswith(prefix, autoescape=True),
                    )
                    .order_by(NosqlTable.name)
                    .offset(start)
                    .limit(size)
                )
            ).all()
        )
    return {"tb": names, "li": start + len(names) - 1}


def _limits(raw: Any) -> dict[str, Any]:
    """The table limits of a table request, as the JSON API's tableLimits."""
    if not isinstance(raw, dict):
        raise BorneoError(ILLEGAL_ARGUMENT, "The table limits are not a map.")
    out: dict[str, Any] = {}
    for key, name in (("ru", "maxReadUnits"), ("wu", "maxWriteUnits"), ("sg", "maxStorageInGBs")):
        if raw.get(key) is not None:
            out[name] = raw[key]
    if raw.get("mo") is not None:
        mode = raw["mo"]
        if isinstance(mode, bool) or not isinstance(mode, int) or mode not in CAPACITY_NAMES:
            raise BorneoError(ILLEGAL_ARGUMENT, "The capacity mode is not one this machine knows.")
        out["capacityMode"] = CAPACITY_NAMES[raw["mo"]]
    return out


def _tags(raw: Any) -> dict[str, Any]:
    """The tags of a table request: a JSON object, sent as text."""
    if not isinstance(raw, str):
        raise BorneoError(ILLEGAL_ARGUMENT, "The tags are not text.")
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        raise BorneoError(ILLEGAL_ARGUMENT, "The tags are not a JSON object.") from None
    if not isinstance(value, dict):
        raise BorneoError(ILLEGAL_ARGUMENT, "The tags are not a JSON object.")
    return value


def _index_keys(fields: tuple[Any, ...]) -> list[dict[str, Any]]:
    return [
        {
            "columnName": field.column,
            "jsonPath": field.path,
            "jsonFieldType": type_text(field.type) if field.type is not None else None,
        }
        for field in fields
    ]


async def table_request(frame: Frame) -> dict[str, Any]:
    """One DDL statement: create, alter or drop a table, or create or drop an index."""
    text = frame.payload.get("st")
    if not isinstance(text, str):
        raise BorneoError(ILLEGAL_ARGUMENT, "The table request holds no statement.")
    try:
        statement = parse(text)
    except SqlError as error:
        raise BorneoError(ILLEGAL_ARGUMENT, str(error)) from None
    compartment = frame.need_compartment()
    who = frame.who
    # Only the settings the client sent are passed on, so that an ALTER does not clear the others.
    common: dict[str, Any] = {"compartmentId": compartment, "ddlStatement": text}
    if frame.payload.get("lm") is not None:
        common["tableLimits"] = _limits(frame.payload.get("lm"))
    if frame.payload.get("ff") is not None:
        common["freeformTags"] = _tags(frame.payload["ff"])
    if frame.payload.get("dt") is not None:
        common["definedTags"] = _tags(frame.payload["dt"])
    etag = frame.payload.get("et")
    if isinstance(statement, CreateTable):
        await tables.create_table(who, common | {"name": statement.name}, frame.now)
        return _table_result(await _named(frame, statement.name, compartment))
    if isinstance(statement, AlterTable):
        await tables.update_table(who, statement.name, common, frame.now, etag)
        return _table_result(await _named(frame, statement.name, compartment))
    if isinstance(statement, DropTable):
        await tables.delete_table(who, statement.name, compartment, statement.if_exists, frame.now)
        return {"cc": compartment, "n": statement.name, "as": DROPPED}
    if isinstance(statement, CreateIndex):
        body = {
            "name": statement.name,
            "compartmentId": compartment,
            "keys": _index_keys(statement.fields),
            "isIfNotExists": statement.if_not_exists,
        }
        await tables.create_index(who, statement.table, body, frame.now)
        return _table_result(await _named(frame, statement.table, compartment))
    if isinstance(statement, DropIndex):
        await tables.delete_index(
            who, statement.table, statement.name, compartment, statement.if_exists, frame.now
        )
        return _table_result(await _named(frame, statement.table, compartment))
    raise BorneoError(OPERATION_NOT_SUPPORTED, "That statement is not a table statement.")


async def _named(frame: Frame, name: str, compartment: str) -> NosqlTable:
    table = await rows.find_table(frame.session, name.lower(), compartment)
    tables._guard(frame.who, table)
    return table
