"""Every tool the assistant has. A new one is added to a list here, with its level."""

from datetime import UTC, datetime
from typing import Any

from app.assistant import events, gcal, gmail, inbox, notes, reactions, reminders
from app.assistant.arguments import Arguments
from app.assistant.browser import tools as browser
from app.assistant.browser.driver import Driver
from app.assistant.gate import Context, Done, Level, Registry, Tool
from app.assistant.when import local


async def current_time(context: Context, arguments: dict[str, Any]) -> Done:
    return Done(f"It is {local(datetime.now(UTC), context.settings)}.")


CLOCK = Tool(
    "current_time",
    "Current time",
    "The date and time where the owner is.",
    Arguments,
    Level.READ,
    current_time,
)


def toolbox(driver: Driver | None = None) -> Registry:
    """The tools. The browser's are there only when a driver is given, that is when it is on."""
    registry = Registry()
    for tool in [
        CLOCK,
        *inbox.TOOLS,
        *gmail.TOOLS,
        *gcal.TOOLS,
        *events.TOOLS,
        *reminders.TOOLS,
        *notes.TOOLS,
        *reactions.TOOLS,
        *(browser.tools(driver) if driver else []),
    ]:
        registry.add(tool)
    return registry
