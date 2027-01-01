"""What a change of a deal's stage does in its CRM. Called by the row change route, under the book's
lock, before anything is committed: a refusal here leaves the whole change unsaved."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.crm.scope import crm_of_table, stage_choices, table_of
from app.models import CrmEntry, TableColumn, TableRow

REMOVED = "Removed stage"
WHY_LOST = "Say why the deal was lost."


@dataclass(frozen=True)
class NewDeals:
    """What a deal gets when it is made or imported into a CRM's deals table: the first stage when
    it has none. A deal made by hand as Lost also needs its reason; an import does not."""

    stage: str
    first: str
    lost: str
    reason: str

    def fill(self, cells: dict[str, Any], *, by_hand: bool) -> dict[str, Any]:
        kept = dict(cells)
        if kept.get(self.stage) is None:
            kept[self.stage] = self.first
        if by_hand and kept[self.stage] == self.lost and not kept.get(self.reason):
            raise HTTPException(422, WHY_LOST)
        return kept


async def new_deals(session: AsyncSession, table_id: UUID) -> NewDeals | None:
    """The rules for new deals of this table, or None when the table is not a CRM's deals."""
    crm = await crm_of_table(session, table_id)
    if crm is None or table_of(crm, "deals") != table_id:
        return None
    first = (await stage_choices(session, crm.roles))[0]["id"]
    return NewDeals(
        stage=crm.roles["deals.stage"],
        first=first,
        lost=crm.roles["deals.lost"],
        reason=crm.roles["deals.lost_because"],
    )


async def last_move(session: AsyncSession, row: TableRow) -> datetime:
    """When the deal last moved stage, or when it was made if it never moved."""
    moved = await session.scalar(
        select(func.max(CrmEntry.at)).where(CrmEntry.row_id == row.id, CrmEntry.kind == "stage")
    )
    return moved or row.created_at


async def after_change(
    session: AsyncSession,
    table_id: UUID,
    columns: list[TableColumn],
    changed: list[TableRow],
    before: dict[UUID, dict[str, Any]],
    user_id: UUID,
    now: datetime,
) -> None:
    """Writes a timeline line for each deal whose stage moved, with the days it stood in the stage
    it left. Moving to Lost needs the reason in the same change or already kept; moving to Won
    sets the close day when it is empty. `before` holds the cells of each changed row before the
    change."""
    crm = await crm_of_table(session, table_id)
    if crm is None or table_of(crm, "deals") != table_id:
        return
    stage_key = crm.roles["deals.stage"]
    stage = next(column for column in columns if str(column.id) == stage_key)
    names = {choice["id"]: choice["name"] for choice in stage.options["choices"]}
    for row in changed:
        new = row.cells.get(stage_key)
        if new is None or new == before[row.id].get(stage_key):
            continue
        days = (now - await last_move(session, row)).days
        moved_to = names.get(new, REMOVED)
        if new == crm.roles["deals.lost"] and not row.cells.get(crm.roles["deals.lost_because"]):
            raise HTTPException(422, WHY_LOST)
        if new == crm.roles["deals.won"] and row.cells.get(crm.roles["deals.close_day"]) is None:
            row.cells = {**row.cells, crm.roles["deals.close_day"]: now.date().isoformat()}
        session.add(
            CrmEntry(
                crm_id=crm.id,
                row_id=row.id,
                kind="stage",
                text=f"Moved to {moved_to}",
                days=days,
                user_id=user_id,
                at=now,
            )
        )
