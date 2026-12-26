"""Notes, memory and email drafts. The owner reads, edits and deletes them on the web page."""

from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select

from app.assistant.arguments import Arguments, Body
from app.assistant.gate import Context, Done, Level, Tool
from app.assistant.owned import delete_tool, mine
from app.assistant.text import marked
from app.assistant.undo import record, snapshot
from app.models import AssistantNote

Kind = Literal["memory", "note", "draft"]


class NewNote(Arguments):
    content: Body
    kind: Kind = "note"


class ChangeNote(Arguments):
    id: UUID
    content: Body


class FindNotes(Arguments):
    query: str = ""


async def save(context: Context, arguments: dict[str, Any]) -> Done:
    note = AssistantNote(
        user_id=context.owner,
        kind=arguments["kind"],
        content=arguments["content"],
        tainted=context.tainted,
    )
    context.session.add(note)
    await context.session.flush()
    return Done(f"Saved with id {note.id}.", undo=record("note", note, None))


async def change(context: Context, arguments: dict[str, Any]) -> Done:
    note = await mine(context, AssistantNote, UUID(arguments["id"]))
    before = snapshot("note", note)
    note.content = arguments["content"]
    note.updated_at = context.now
    note.tainted = note.tainted or context.tainted
    return Done("Changed.", undo=record("note", note, before))


async def find(context: Context, arguments: dict[str, Any]) -> Done:
    rows = await context.session.scalars(
        select(AssistantNote)
        .where(
            AssistantNote.user_id == context.owner,
            AssistantNote.content.icontains(arguments["query"], autoescape=True),
        )
        .order_by(AssistantNote.updated_at.desc())
        .limit(30)
    )
    found = list(rows)
    data = [{"id": str(row.id), "kind": row.kind, "content": row.content[:1000]} for row in found]
    return Done(marked(data), tainted=any(row.tainted for row in found))


def describe(note: AssistantNote, context: Context) -> str:
    return f"{note.kind}\n{note.content}"


TOOLS = [
    Tool("list_notes", "List notes", "Find notes, memory and drafts.", FindNotes, Level.READ, find),
    Tool(
        "save_note",
        "Save a note",
        "Save a note, a memory (a lasting fact about the owner) or an email draft.",
        NewNote,
        Level.SMALL,
        save,
        asks_when_tainted=False,
    ),
    Tool(
        "change_note",
        "Change a note",
        "Replace the text of a note, memory or draft.",
        ChangeNote,
        Level.SMALL,
        change,
        asks_when_tainted=False,
    ),
    delete_tool("delete_note", "Delete this note", AssistantNote, describe),
]
