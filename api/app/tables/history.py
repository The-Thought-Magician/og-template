"""What changed in a row: each changed cell as [old, new], with who and when.

A change of cells, links or files writes one entry for the row in the same transaction. Only the
cells that differ are kept, and nothing is kept when none does. A row keeps its last 50 entries.
Link and file cells are kept as the names at that time, at most 20 of them and a count.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.files import ATTACHED
from app.models import File, RowChange, RowFile, RowLink, TableColumn, TableRow, TeamMember, User
from app.tables.computed_kinds import COMPUTED
from app.tables.formula_sql import as_text, reference, text_kind
from app.tables.kinds import link_columns
from app.tables.reads import Context
from app.tables.shape import columns_of

router = APIRouter(prefix="/api")

KEPT = 50
NAMES_SHOWN = 20
TEXT_CUT = 1000
WORKED_OUT = frozenset({"created_at", "updated_at", "created_by"})
PAIRED = frozenset({"link", "file"})
NO_CHOICE = "Removed choice"
FORMER = "Former member"
ANYONE = "Team member"

# A row's value per column: plain values as stored, and linked or attached rows as (id, name)
# pairs, sorted by id.
State = dict[UUID, dict[str, Any]]


class Cell(BaseModel):
    column_id: UUID
    title: str
    kind: str
    old: Any
    new: Any


class Change(BaseModel):
    id: UUID
    who: str
    at: datetime
    cells: list[Cell]


def recorded(columns: list[TableColumn]) -> list[TableColumn]:
    """The columns history keeps: the stored ones. A worked-out column holds no value to keep."""
    return [c for c in columns if c.kind not in WORKED_OUT and c.kind not in COMPUTED]


async def linked_pairs(
    session: AsyncSession, ctx: Context, column: TableColumn, row_ids: list[UUID]
) -> dict[UUID, list[list[str]]]:
    """Each row's linked rows, as [id, name], in one query for the column. The name is the first
    column of the linked table, read as it is shown, so a formula can be the name too."""
    key, owner, linked = link_columns(column)
    head = min(
        (c for c in ctx.columns.values() if c.table_id == UUID(column.options["table"])),
        key=lambda c: (c.position, c.id),
    )
    name = as_text(reference(head, TableRow, ctx), text_kind(head, ctx), ctx)
    found = await session.execute(
        select(owner, linked, name)
        .select_from(RowLink)
        .join(TableRow, TableRow.id == linked)
        .where(RowLink.column_id == key, owner.in_(row_ids))
        .order_by(linked)
    )
    pairs: dict[UUID, list[list[str]]] = {}
    for row_id, target, label in found:
        pairs.setdefault(row_id, []).append([str(target), label or ""])
    return pairs


async def attached_pairs(
    session: AsyncSession, column: TableColumn, row_ids: list[UUID]
) -> dict[UUID, list[list[str]]]:
    found = await session.execute(
        select(RowFile.row_id, File.id, File.name)
        .join(File, File.id == RowFile.file_id)
        .where(RowFile.column_id == column.id, RowFile.row_id.in_(row_ids), ATTACHED)
        .order_by(File.id)
    )
    pairs: dict[UUID, list[list[str]]] = {}
    for row_id, file, name in found:
        pairs.setdefault(row_id, []).append([str(file), name])
    return pairs


async def state_of(
    session: AsyncSession, ctx: Context, columns: list[TableColumn], rows: list[TableRow]
) -> State:
    """Each row's value per column, as history keeps it. Call it before a change and after it."""
    ids = [row.id for row in rows]
    kept = recorded(columns)
    state: State = {row.id: {str(c.id): row.cells.get(str(c.id)) for c in kept} for row in rows}
    for column in kept:
        if column.kind not in PAIRED:
            continue
        found = (
            await linked_pairs(session, ctx, column, ids)
            if column.kind == "link"
            else await attached_pairs(session, column, ids)
        )
        for row_id in ids:
            state[row_id][str(column.id)] = found.get(row_id, [])
    return state


def summary(pairs: list[list[str]]) -> dict[str, Any]:
    """Linked or attached rows as they were: their names, at most 20, and the count."""
    return {"names": [name for _, name in pairs[:NAMES_SHOWN]], "count": len(pairs)}


def cut(value: object) -> object:
    return value[:TEXT_CUT] if isinstance(value, str) else value


def ids_of(pairs: object) -> list[str]:
    return [pair[0] for pair in pairs] if isinstance(pairs, list) else []


async def write(
    session: AsyncSession,
    columns: list[TableColumn],
    before: State,
    after: State,
    user_id: UUID | None,
    now: datetime,
) -> None:
    """Writes one entry for each row whose cells differ, then keeps only the last KEPT entries."""
    entries: list[RowChange] = []
    for row_id, old_state in before.items():
        cells: dict[str, Any] = {}
        for column in columns:
            if column.kind in WORKED_OUT:
                continue
            key = str(column.id)
            old, new = old_state.get(key), after[row_id].get(key)
            if column.kind in PAIRED:
                if ids_of(old) != ids_of(new):
                    cells[key] = [summary(old or []), summary(new or []), column.kind]
            elif old != new:
                cells[key] = [cut(old), cut(new), column.kind]
        if cells:
            entries.append(RowChange(row_id=row_id, user_id=user_id, cells=cells, created_at=now))
    if not entries:
        return
    session.add_all(entries)
    await session.flush()
    ranked = (
        select(
            RowChange.id,
            func.row_number()
            .over(
                partition_by=RowChange.row_id,
                order_by=(RowChange.created_at.desc(), RowChange.id.desc()),
            )
            .label("rank"),
        )
        .where(RowChange.row_id.in_([entry.row_id for entry in entries]))
        .subquery()
    )
    await session.execute(
        delete(RowChange).where(RowChange.id.in_(select(ranked.c.id).where(ranked.c.rank > KEPT)))
    )


async def record(
    session: AsyncSession,
    ctx: Context,
    columns: list[TableColumn],
    rows: list[TableRow],
    before: State,
    user_id: UUID | None,
) -> None:
    """Writes the entries of the rows changed since `before`. Call after the change is flushed."""
    kept = recorded(columns)
    after = await state_of(session, ctx, kept, rows)
    await write(session, kept, before, after, user_id, datetime.now(UTC))


def name_of(people: dict[UUID, str | None], user_id: UUID | None) -> str:
    if user_id is None or user_id not in people:
        return FORMER
    return people[user_id] or ANYONE


def shown_value(
    kind: str, options: dict[str, Any], value: object, people: dict[UUID, str | None]
) -> object:
    """A stored value as history shows it, by the kind it had when it was written: a choice or
    person by its present name, when it still has one."""
    if kind == "choice":
        names = {choice["id"]: choice["name"] for choice in options.get("choices", [])}
        return None if value is None else names.get(str(value), NO_CHOICE)
    if kind == "choices":
        names = {choice["id"]: choice["name"] for choice in options.get("choices", [])}
        items = value if isinstance(value, list) else []
        return [names.get(str(item), NO_CHOICE) for item in items]
    if kind == "person":
        return None if value is None else name_of(people, UUID(str(value)))
    return value


async def people_of(session: AsyncSession, team_id: UUID) -> dict[UUID, str | None]:
    found = await session.execute(
        select(User.id, User.name)
        .join(TeamMember, TeamMember.user_id == User.id)
        .where(TeamMember.team_id == team_id)
    )
    return {user: name for user, name in found}


@router.get("/rows/{row_id}/history")
async def show_history(row_id: UUID, user: CurrentUser, session: Session) -> list[Change]:
    row, book, _ = await find(session, TableRow, row_id, user.id, "viewer")
    entries = await session.scalars(
        select(RowChange)
        .where(RowChange.row_id == row_id)
        .order_by(RowChange.created_at.desc(), RowChange.id.desc())
    )
    columns = {str(column.id): column for column in await columns_of(session, row.table_id)}
    people = await people_of(session, book.team_id)
    shown: list[Change] = []
    for entry in entries:
        cells = []
        for key, pair in entry.cells.items():
            column = columns.get(key)
            if column is None:
                continue
            old, new, kind = pair
            if kind not in PAIRED:
                old, new = (shown_value(kind, column.options, v, people) for v in (old, new))
            cells.append(Cell(column_id=column.id, title=column.title, kind=kind, old=old, new=new))
        who = name_of(people, entry.user_id)
        shown.append(Change(id=entry.id, who=who, at=entry.created_at, cells=cells))
    return shown
