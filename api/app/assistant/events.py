"""The assistant's own calendar."""

from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select

from app.assistant.arguments import Arguments, Line
from app.assistant.gate import Context, Done, Failed, Level, Tool
from app.assistant.owned import delete_tool, mine
from app.assistant.text import marked
from app.assistant.undo import record, snapshot
from app.assistant.when import When, aware, local
from app.models import AssistantEvent


class NewEvent(Arguments):
    title: Line
    starts_at: When
    ends_at: When | None = None
    details: str = ""


class ChangeEvent(Arguments):
    id: UUID
    title: Line | None = None
    starts_at: When | None = None
    ends_at: When | None = None
    details: str | None = None


class Range(Arguments):
    after: When | None = None
    before: When | None = None


def _check(event: AssistantEvent) -> None:
    if event.ends_at and event.ends_at < event.starts_at:
        raise Failed("An event cannot end before it starts.")


async def create(context: Context, arguments: dict[str, Any]) -> Done:
    params = NewEvent.model_validate(arguments)
    event = AssistantEvent(
        user_id=context.owner,
        title=params.title,
        starts_at=aware(params.starts_at, context.settings),
        ends_at=params.ends_at and aware(params.ends_at, context.settings),
        details=params.details[:2000],
        tainted=context.tainted,
    )
    _check(event)
    context.session.add(event)
    await context.session.flush()
    return Done(f"Created the event with id {event.id}.", undo=record("event", event, None))


async def change(context: Context, arguments: dict[str, Any]) -> Done:
    params = ChangeEvent.model_validate(arguments)
    event = await mine(context, AssistantEvent, params.id)
    before = snapshot("event", event)
    if params.title is not None:
        event.title = params.title
    if params.starts_at is not None:
        event.starts_at = aware(params.starts_at, context.settings)
    if params.ends_at is not None:
        event.ends_at = aware(params.ends_at, context.settings)
    if params.details is not None:
        event.details = params.details[:2000]
    event.tainted = event.tainted or context.tainted
    _check(event)
    return Done("Changed the event.", undo=record("event", event, before))


def describe(event: AssistantEvent, context: Context) -> str:
    lines = [event.title, f"Starts: {local(event.starts_at, context.settings)}"]
    if event.ends_at:
        lines.append(f"Ends: {local(event.ends_at, context.settings)}")
    if event.details:
        lines.append(event.details)
    return "\n".join(lines)


async def find(context: Context, arguments: dict[str, Any]) -> Done:
    params = Range.model_validate(arguments)
    after = aware(params.after, context.settings) if params.after else context.now - timedelta(1)
    query = select(AssistantEvent).where(
        AssistantEvent.user_id == context.owner, AssistantEvent.starts_at >= after
    )
    if params.before:
        query = query.where(AssistantEvent.starts_at < aware(params.before, context.settings))
    rows = list(await context.session.scalars(query.order_by(AssistantEvent.starts_at).limit(50)))
    found = [{"id": str(row.id), "event": describe(row, context)} for row in rows]
    return Done(marked(found), tainted=any(row.tainted for row in rows))


TOOLS = [
    Tool(
        "list_events",
        "List events",
        "List calendar events, from yesterday unless `after` is given.",
        Range,
        Level.READ,
        find,
    ),
    Tool(
        "create_event",
        "Create an event",
        "Add an event to the owner's calendar. Nobody is invited.",
        NewEvent,
        Level.SMALL,
        create,
        asks_when_tainted=False,
    ),
    Tool(
        "change_event",
        "Change an event",
        "Change the given fields of an event.",
        ChangeEvent,
        Level.SMALL,
        change,
        asks_when_tainted=False,
    ),
    delete_tool("delete_event", "Delete this calendar event", AssistantEvent, describe),
]
