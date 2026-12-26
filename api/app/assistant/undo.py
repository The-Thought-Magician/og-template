"""Taking back a small action. It stores the row as it was, and as the action left it."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AssistantEvent, AssistantNote, AssistantReactions, AssistantReminder

Row = AssistantEvent | AssistantNote | AssistantReactions | AssistantReminder
KINDS: dict[str, tuple[type[Row], tuple[str, ...]]] = {
    "event": (AssistantEvent, ("title", "starts_at", "ends_at", "details")),
    "note": (AssistantNote, ("kind", "content")),
    "reactions": (AssistantReactions, ("moments",)),
    "reminder": (AssistantReminder, ("text", "ask_ai", "due_at", "repeat")),
}


def snapshot(kind: str, row: Row) -> dict[str, Any]:
    values = {name: getattr(row, name) for name in KINDS[kind][1]}
    return {
        name: value.timestamp() if isinstance(value, datetime) else value
        for name, value in values.items()
    }


def record(kind: str, row: Row, before: dict[str, Any] | None) -> dict[str, Any]:
    return {"kind": kind, "id": str(row.id), "before": before, "after": snapshot(kind, row)}


async def revert(session: AsyncSession, owner: UUID, undo: dict[str, Any]) -> bool:
    """False when the row is gone or has changed since the action."""
    model = KINDS[undo["kind"]][0]
    row = await session.get(model, UUID(undo["id"]), with_for_update=True)
    if row is None or row.user_id != owner or snapshot(undo["kind"], row) != undo["after"]:
        return False
    before = undo["before"]
    if before is None:
        await session.delete(row)
        return True
    for name, value in before.items():
        is_time = isinstance(value, float) and name.endswith("_at")
        setattr(row, name, datetime.fromtimestamp(value).astimezone() if is_time else value)
    return True
