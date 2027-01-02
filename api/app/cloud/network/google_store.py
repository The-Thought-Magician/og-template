"""Reads and changes the Google network resources in one transaction. A change takes the row
lock first, so two calls on one resource run one after the other. A create runs in a savepoint,
so a name taken at the same moment is refused as taken, and not as a crash."""

from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.cloud.network.google_values import exists, missing
from app.cloud.network.tables_google import NetworkGoogleResource

Row = NetworkGoogleResource
BATCH = 200


def _where(
    service: str, project: str, location: str | None, collection: str, parent: str | None
) -> list[ColumnElement[bool]]:
    clauses = [
        NetworkGoogleResource.service == service,
        NetworkGoogleResource.project == project,
        NetworkGoogleResource.collection == collection,
    ]
    if location is not None:
        clauses.append(NetworkGoogleResource.location == location)
    if parent is not None:
        clauses.append(NetworkGoogleResource.parent == parent)
    return clauses


async def find(
    session: AsyncSession,
    service: str,
    project: str,
    collection: str,
    name: str,
    *,
    location: str | None = None,
    parent: str = "",
    lock: bool = False,
) -> Row | None:
    """One resource, or None. `lock` takes its row until the transaction ends."""
    query = select(Row).where(
        *_where(service, project, location, collection, parent), Row.name == name
    )
    if lock:
        query = query.with_for_update()
    return (await session.execute(query)).scalar_one_or_none()


async def must(
    session: AsyncSession,
    service: str,
    project: str,
    collection: str,
    name: str,
    kind: str,
    *,
    location: str | None = None,
    parent: str = "",
    lock: bool = False,
) -> Row:
    row = await find(
        session, service, project, collection, name,
        location=location, parent=parent, lock=lock,
    )  # fmt: skip
    if row is None:
        raise missing(kind, name)
    return row


async def create(
    session: AsyncSession,
    service: str,
    project: str,
    collection: str,
    name: str,
    body: dict[str, Any],
    now: datetime,
    *,
    kind: str,
    location: str = "global",
    parent: str = "",
) -> Row:
    """Adds a resource. A name already taken is refused as taken."""
    row = Row(
        service=service, project=project, location=location, collection=collection,
        parent=parent, name=name, body=body, version=1, created_at=now, updated_at=now,
    )  # fmt: skip
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:
        raise exists(kind, name) from None
    return row


async def save(session: AsyncSession, row: Row, body: dict[str, Any], now: datetime) -> None:
    """Replaces the document and counts the version up. A new dict, so the change is written."""
    row.body = body
    row.version = (row.version or 0) + 1
    row.updated_at = now
    await session.flush()


async def remove(session: AsyncSession, row: Row) -> None:
    await session.execute(delete(Row).where(Row.id == row.id))


async def page(
    session: AsyncSession,
    service: str,
    project: str,
    collection: str,
    *,
    location: str | None = None,
    parent: str | None = None,
    after: str | None,
    limit: int,
    keep: Callable[[Row], bool],
) -> tuple[list[Row], str | None]:
    """Up to `limit` rows after the name `after`, in name order, that `keep` accepts. Returns the
    rows and the name to continue after, or None at the end."""
    out: list[Row] = []
    cursor = after
    while len(out) < limit:
        query = select(Row).where(*_where(service, project, location, collection, parent))
        if cursor is not None:
            query = query.where(Row.name > cursor)
        query = query.order_by(Row.name).limit(BATCH)
        batch = list((await session.execute(query)).scalars())
        for row in batch:
            cursor = row.name
            if keep(row):
                out.append(row)
                if len(out) == limit:
                    break
        if len(batch) < BATCH or len(out) == limit:
            break
    more = (
        cursor is not None
        and len(out) == limit
        and await _more(session, service, project, collection, location, parent, cursor)
    )
    return out, (cursor if more else None)


async def _more(
    session: AsyncSession,
    service: str,
    project: str,
    collection: str,
    location: str | None,
    parent: str | None,
    after: str,
) -> bool:
    query = select(Row.id).where(
        *_where(service, project, location, collection, parent), Row.name > after
    ).limit(1)  # fmt: skip
    return (await session.execute(query)).first() is not None


async def everything(session: AsyncSession, service: str, collection: str) -> list[Row]:
    """Every row of one collection of one service, for the DNS server and the proxy reload."""
    query = select(Row).where(Row.service == service, Row.collection == collection)
    return list((await session.execute(query)).scalars())
