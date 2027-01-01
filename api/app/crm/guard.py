"""What a CRM keeps. Its tables and columns that have a meaning can be renamed, but not removed and
not changed in kind. Every change calls these checks first, dry runs included."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.crm.scope import crm_of_table
from app.models import TableColumn

TABLE_KEPT = "This table is part of a CRM, so it cannot be removed."
COLUMN_KEPT = "This column is part of a CRM, so it cannot be removed."
KIND_KEPT = "This column is part of a CRM, so its kind cannot change."


async def refuse_table_in_crm(session: AsyncSession, table_id: UUID) -> None:
    """Refuses with 409 when the table is one of a CRM's three tables."""
    crm = await crm_of_table(session, table_id)
    if crm is not None and str(table_id) in crm.roles.values():
        raise HTTPException(409, TABLE_KEPT)


async def refuse_column_in_crm(session: AsyncSession, column: TableColumn, *, kind: bool) -> None:
    """Refuses with 409 when the column has a meaning in its CRM, or is the other side of a link
    that has one. With `kind`, a change of kind is refused; otherwise a removal."""
    crm = await crm_of_table(session, column.table_id)
    if crm is None:
        return
    held = set(crm.roles.values())
    partner = column.options.get("partner")
    if str(column.id) in held or (partner is not None and partner in held):
        raise HTTPException(409, KIND_KEPT if kind else COLUMN_KEPT)
