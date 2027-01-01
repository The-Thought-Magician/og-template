"""Taking back a small action. It stores the row as it was, and as the action left it."""

from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.mail_parts import draft_of, draft_update
from app.models import AssistantEvent, AssistantNote, AssistantReactions, AssistantReminder

if TYPE_CHECKING:
    from app.assistant.google_api import Google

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


async def revert(
    session: AsyncSession, owner: UUID, undo: dict[str, Any], google: "Google | None"
) -> bool:
    """False when the row is gone or has changed since the action. A refused Google call raises
    `Failed`, which the gate turns into the reason."""
    if undo["kind"] == "mail_labels":
        return google is not None and await _revert_labels(session, owner, google, undo)
    if undo["kind"] == "mail_draft":
        return google is not None and await _revert_draft(session, owner, google, undo)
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


def thread_labels(reply: dict[str, Any]) -> set[str]:
    return {label for message in reply.get("messages", []) for label in message["labelIds"]}


async def _revert_labels(
    session: AsyncSession, owner: UUID, google: "Google", undo: dict[str, Any]
) -> bool:
    """Puts a mail thread's labels back, if they are still what the action left."""
    thread = undo["thread"]
    shown = (
        await google.call(
            session, owner, "mail", "GET", f"threads/{thread}", params={"format": "minimal"}
        )
        or {}
    )
    before, after = set(undo["before"]), set(undo["after"])
    if thread_labels(shown) != after:
        return False
    await google.call(
        session,
        owner,
        "mail",
        "POST",
        f"threads/{thread}/modify",
        json={"addLabelIds": sorted(before - after), "removeLabelIds": sorted(after - before)},
    )
    return True


async def _revert_draft(
    session: AsyncSession, owner: UUID, google: "Google", undo: dict[str, Any]
) -> bool:
    """Puts a draft's address, subject and text back, if they still read as the action left them.
    The draft is not sent."""
    draft = draft_of(
        await google.call(
            session, owner, "mail", "GET", f"drafts/{undo['id']}", params={"format": "full"}
        )
        or {}
    )
    after, before = undo["after"], undo["before"]
    if (draft["to"], draft["subject"], draft["body"]) != (
        after["to"],
        after["subject"],
        after["body"],
    ):
        return False
    await google.call(
        session,
        owner,
        "mail",
        "PUT",
        f"drafts/{undo['id']}",
        json=draft_update(
            undo["id"],
            undo["thread"],
            before["to"],
            before["subject"],
            before["body"],
            before["reply"],
        ),
    )
    return True
