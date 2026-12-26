"""The owner's own rows, and the description of one before it is deleted."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

from app.assistant.arguments import ById
from app.assistant.gate import Context, Done, Failed, Level, Tool
from app.assistant.text import visible
from app.assistant.undo import Row


async def mine[T: Row](context: Context, model: type[T], row_id: UUID) -> T:
    row = await context.session.get(model, row_id, with_for_update=True)
    if row is None or row.user_id != context.owner:
        raise Failed("There is nothing with that id.")
    return row


def delete_tool[T: Row](
    name: str, title: str, model: type[T], describe: Callable[[T, Context], str]
) -> Tool:
    """A tool that asks, shows the whole thing, and deletes only if it still reads the same."""

    async def prepare(context: Context, params: ById) -> dict[str, Any]:
        row = await mine(context, model, params.id)
        return {"id": str(row.id), "what": describe(row, context)}

    async def run(context: Context, arguments: dict[str, Any]) -> Done:
        row = await mine(context, model, UUID(arguments["id"]))
        if describe(row, context) != arguments["what"]:
            raise Failed("It changed since you were asked. Nothing was deleted.")
        await context.session.delete(row)
        return Done("Deleted.")

    return Tool(
        name,
        title,
        f"{title}. The owner is asked first.",
        ById,
        Level.ASK,
        run,
        prepare=prepare,
        preview=lambda stored: f"{title}\n{visible(stored['what'])}",
    )
