"""What a change of a deal's stage does in its CRM. Called by the row change route, under the book's
lock, before anything is committed: a refusal here leaves the whole change unsaved."""

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.crm.scope import crm_of_table, table_of
from app.models import CrmEntry, TableColumn, TableRow

REMOVED = "Removed stage"
WHY_LOST = "Say why the deal was lost."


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
