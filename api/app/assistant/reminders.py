"""Reminders and scheduled prompts. The worker is what fires them."""

from datetime import datetime
from typing import Any

from sqlalchemy import select

from app.assistant.arguments import Arguments, Line
from app.assistant.gate import Context, Done, Failed, Level, Tool
from app.assistant.owned import delete_tool
from app.assistant.text import marked, visible
from app.assistant.undo import record
from app.assistant.when import Repeat, When, aware, local
from app.models import AssistantReminder


class NewReminder(Arguments):
    text: Line
    at: When
    repeat: Repeat = "once"
    ask_ai: bool = False


def _kind(ask_ai: bool) -> str:
    return "A prompt the assistant runs" if ask_ai else "A reminder"


def preview(stored: dict[str, Any]) -> str:
    return "\n".join(
        [
            f"Create: {_kind(stored['ask_ai']).lower()}",
            f"Text: {visible(stored['text'])}",
            f"When: {stored['when']}",
            f"Repeats: {stored['repeat']}",
        ]
    )


async def prepare(context: Context, params: NewReminder) -> dict[str, Any]:
    at = aware(params.at, context.settings)
    return {
        "text": params.text,
        "at": at.isoformat(),
        "when": local(at, context.settings),
        "repeat": params.repeat,
        "ask_ai": params.ask_ai,
    }


async def create(context: Context, arguments: dict[str, Any]) -> Done:
    at = datetime.fromisoformat(arguments["at"])
    if at <= context.now:
        raise Failed("That time has passed. Give a time in the future.")
    reminder = AssistantReminder(
        user_id=context.owner,
        text=arguments["text"],
        ask_ai=arguments["ask_ai"],
        starts_at=at,
        due_at=at,
        repeat=arguments["repeat"],
        tainted=context.tainted,
    )
    context.session.add(reminder)
    await context.session.flush()
    return Done(f"Created with id {reminder.id}.", undo=record("reminder", reminder, None))


def describe(reminder: AssistantReminder, context: Context) -> str:
    return "\n".join(
        [
            _kind(reminder.ask_ai),
            reminder.text,
            f"First: {local(reminder.starts_at, context.settings)}",
            f"Repeats: {reminder.repeat}",
        ]
    )


async def find(context: Context, arguments: dict[str, Any]) -> Done:
    rows = list(
        await context.session.scalars(
            select(AssistantReminder)
            .where(
                AssistantReminder.user_id == context.owner, AssistantReminder.due_at.is_not(None)
            )
            .order_by(AssistantReminder.due_at)
            .limit(50)
        )
    )
    found = [
        {
            "id": str(row.id),
            "reminder": describe(row, context),
            "next": local(row.due_at, context.settings),
        }
        for row in rows
        if row.due_at
    ]
    return Done(marked(found), tainted=any(row.tainted for row in rows))


TOOLS = [
    Tool(
        "list_reminders",
        "List reminders",
        "List what is still to come.",
        Arguments,
        Level.READ,
        find,
    ),  # fmt: skip
    Tool(
        "create_reminder",
        "Create a reminder",
        "Remind the owner at a time, once or repeating. With ask_ai true, the text is a request "
        "that you carry out at that time, such as a morning summary.",
        NewReminder,
        Level.SMALL,
        create,
        prepare=prepare,
        preview=preview,
        # The text is sent to the owner's phone later, and a prompt runs by itself.
        asks_when_tainted=True,
    ),
    delete_tool("delete_reminder", "Delete this reminder", AssistantReminder, describe),
]
