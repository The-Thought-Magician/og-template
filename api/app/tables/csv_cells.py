"""What a cell of an imported file stores, in a column of a kind.

The text is turned into what the kind checks: yes or no into a checkbox, a name into the id of its
choice, a day into midnight in UTC for a column that keeps a time. The kind then checks the value as
it checks a typed one, so an imported cell is held to the same rules as any other cell.
"""

from typing import Any

from app.tables.csv_read import DAY, WORDS
from app.tables.kinds import KINDS, Scope

PICK_CHOICE = "Pick one of the choices."
PICK_CHOICES = "Pick choices from the list."
NOT_A_DAY = "Use a date like 2026-12-31."
NOT_A_TICK = "Tick it or leave it empty."


def names_of(options: dict[str, Any]) -> dict[str, str]:
    """Each choice's id by its name, whatever the case."""
    return {choice["name"].casefold(): choice["id"] for choice in options["choices"]}


def choice_of(options: dict[str, Any], text: str) -> str:
    found = names_of(options).get(text.casefold())
    if found is None:
        raise ValueError(PICK_CHOICE)
    return found


def choices_of(options: dict[str, Any], text: str) -> list[str]:
    """The ids of a list of names: the whole text as one name, else its parts split by commas."""
    names = names_of(options)
    if text.casefold() in names:
        return [names[text.casefold()]]
    parts = [part.strip().casefold() for part in text.split(",")]
    if any(part not in names for part in parts):
        raise ValueError(PICK_CHOICES)
    return [names[part] for part in parts]


async def stored(scope: Scope, kind: str, options: dict[str, Any], text: str) -> object:
    """What to store for a text, None when it is empty. Raises ValueError with a sentence when the
    kind refuses it. Only the kinds an import may write are given here."""
    if not text:
        return None
    if kind == "checkbox":
        if text.casefold() not in WORDS:
            raise ValueError(NOT_A_TICK)
        return await KINDS[kind].check(scope, options, WORDS[text.casefold()])
    if kind == "choice":
        return await KINDS[kind].check(scope, options, choice_of(options, text))
    if kind == "choices":
        return await KINDS[kind].check(scope, options, choices_of(options, text))
    if kind == "date":
        if not options["time"] and DAY.fullmatch(text) is None:
            raise ValueError(NOT_A_DAY)
        if options["time"] and DAY.fullmatch(text) is not None:
            text = f"{text}T00:00:00+00:00"
    return await KINDS[kind].check(scope, options, text)
