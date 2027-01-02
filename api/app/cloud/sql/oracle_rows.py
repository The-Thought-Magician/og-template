"""Loading, locking and paging the rows of Oracle's SQL part.

A key may use only the names that start with its prefix (`--sql PREFIX`). A row the key may not use
is answered as missing, so a caller cannot tell an instance of another key from no instance at all.
Every change locks its row first, so two changes sent at once run one after the other.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import Select, false, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.expression import ColumnElement

from app.cloud import auth, secret_store
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.sql import oracle_shape as shape
from app.cloud.sql.tables_oracle import (
    OracleSqlBackup,
    OracleSqlInstance,
    SqlCacheUser,
    SqlConfigSet,
    SqlWorkRequest,
)

# The name a page token is sealed under, so a token of another list is refused.
PAGE_CLOUD = "oracle-sql"


# The kind of a backup of a cache cluster. Autonomous Database backups have other kinds.
CACHE_BACKUP_KIND = "CACHE"


def may_use(caller: Caller, name: str) -> bool:
    prefix = caller.sql_prefix
    return prefix is not None and name.startswith(prefix)


async def _fetch(session: AsyncSession, caller: Caller, stmt: Select[Any], lock: bool) -> Any:
    if lock:
        stmt = stmt.with_for_update()
    row = await session.scalar(stmt)
    if row is None or not may_use(caller, row.name):
        raise shape.MISSING
    return row


async def instance(
    session: AsyncSession, caller: Caller, kind: str, value: str, *, lock: bool = False
) -> OracleSqlInstance:
    """An Autonomous Database (kind "autonomous") or a cache cluster (kind "cluster") by its
    OCID."""
    number = shape.row_number(kind, value)
    stmt = select(OracleSqlInstance).where(
        OracleSqlInstance.id == number, OracleSqlInstance.kind == kind
    )
    return await _fetch(session, caller, stmt, lock)


async def backup(
    session: AsyncSession, caller: Caller, value: str, *, lock: bool = False, cache: bool = False
) -> OracleSqlBackup:
    """A backup by its OCID: of an Autonomous Database, or of a cache cluster when `cache` is set.
    The two kinds share one table, so each lookup names its own kind. The key must see its name."""
    kind_is = OracleSqlBackup.kind == CACHE_BACKUP_KIND
    kind_ok = kind_is if cache else OracleSqlBackup.kind != CACHE_BACKUP_KIND
    stmt = select(OracleSqlBackup).where(
        OracleSqlBackup.id == shape.row_number("backup", value), kind_ok
    )
    return await _fetch(session, caller, stmt, lock)


async def user(
    session: AsyncSession, caller: Caller, value: str, *, lock: bool = False
) -> SqlCacheUser:
    stmt = select(SqlCacheUser).where(SqlCacheUser.id == shape.row_number("user", value))
    return await _fetch(session, caller, stmt, lock)


async def config(
    session: AsyncSession, caller: Caller, value: str, *, lock: bool = False
) -> SqlConfigSet:
    stmt = select(SqlConfigSet).where(SqlConfigSet.id == shape.row_number("config", value))
    return await _fetch(session, caller, stmt, lock)


async def free_name(session: AsyncSession, model: Any, scope: str, name: str) -> None:
    """Refuses a cache user or config set name that a live row of this compartment already uses."""
    live = model.deleted_at.is_(None)
    taken = await session.scalar(
        select(model.id).where(live, model.scope == scope, model.name == name)
    )
    if taken is not None:
        raise Refused("Conflict", "A resource with that name already exists here.", 409)


def touch(call: Call, row: Any) -> None:
    row.updated_at = call.now


def _after(call: Call, query: Mapping[str, str]) -> int:
    token = query.get("page")
    if token is None:
        return 0
    try:
        position = secret_store.open_page(
            auth.server_secret(call.settings), token, PAGE_CLOUD, shape.page_digest(query)
        )
    except ValueError:
        raise shape.invalid("The page token is not valid for this list.") from None
    after = position.get("after")
    if isinstance(after, bool) or not isinstance(after, int):
        raise shape.invalid("The page token is not valid for this list.")
    return after


def visible(model: Any, caller: Caller) -> ColumnElement[bool]:
    """The rows of a model that the key's prefix allows: none without a prefix, else the names under
    it."""
    prefix = caller.sql_prefix
    if prefix is None:
        return false()
    if model is SqlWorkRequest:
        return true()
    return model.name.startswith(prefix, autoescape=True)


async def page(
    call: Call,
    model: Any,
    clauses: Sequence[ColumnElement[bool]],
    query: Mapping[str, str],
) -> tuple[list[Any], str | None]:
    """One page of rows, in id order, and the token of the next page if there is one. The caller
    passes the filters and `visible` in `clauses`, so a page never holds a row the key may not
    see."""
    limit = shape.limit_of(query)
    stmt = (
        select(model)
        .where(model.id > _after(call, query), *clauses)
        .order_by(model.id)
        .limit(limit + 1)
    )
    rows = list((await call.session.scalars(stmt)).all())
    if len(rows) <= limit:
        return rows, None
    rows = rows[:limit]
    token = secret_store.seal_page(
        auth.server_secret(call.settings),
        PAGE_CLOUD,
        shape.page_digest(query),
        {"after": rows[-1].id},
    )
    return rows, token
