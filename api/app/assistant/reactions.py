"""Emoji reactions on the owner's Telegram messages: the moments, the owner's choice and the tools.

A moment's emoji is decided by the app from what the gate recorded, never from the model's words.
"""

import secrets
from collections.abc import Sequence
from typing import Any, Literal
from uuid import UUID

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.arguments import Arguments
from app.assistant.gate import Context, Done, Failed, Level, Tool
from app.assistant.undo import record, snapshot
from app.models import AssistantReactions

# The only emoji Telegram lets a bot react with, in its own order, read on 26 December 2026:
# https://core.telegram.org/bots/api#reactiontypeemoji
ALLOWED = tuple(
    (
        "❤ 👍 👎 🔥 🥰 👏 😁 🤔 🤯 😱 🤬 😢 🎉 🤩 🤮 💩 "
        "🙏 👌 🕊 🤡 🥱 🥴 😍 🐳 ❤‍🔥 🌚 🌭 💯 🤣 ⚡ 🍌 🏆 "
        "💔 🤨 😐 🍓 🍾 💋 🖕 😈 😴 😭 🤓 👻 👨‍💻 👀 🎃 🙈 "
        "😇 😨 🤝 ✍ 🤗 🫡 🎅 🎄 ☃ 💅 🤪 🗿 🆒 💘 🙉 🦄 "
        "😘 💊 🙊 😎 👾 🤷‍♂ 🤷 🤷‍♀ 😡"
    ).split()
)
# Used only when the owner chose them.
RUDE = frozenset("👎 🤬 🤮 💩 🤡 🖕".split())

Moment = Literal["seen", "done", "saved", "waiting", "failed", "stopped"]
Error = Literal["failed", "stopped"]
# A tool call of one turn as the gate recorded it: tool, status, arguments.
Call = tuple[str, str, dict[str, Any]]

DEFAULTS: dict[str, list[str]] = {
    "seen": ["👀", "🤓"],
    "done": ["👍", "👌", "💯"],
    "saved": ["✍", "🫡", "🤝"],
    "waiting": ["🤔", "🙏"],
    "failed": ["😢", "💔"],
    "stopped": ["😴", "🥱"],
}
MEANING = {
    "seen": "a message arrived",
    "done": "it is done",
    "saved": "a reminder or event was saved",
    "waiting": "waiting for the owner's approval",
    "failed": "it failed",
    "stopped": "the AI limit is used up or the assistant is stopped",
}
SAVES = {"create_reminder", "create_event", "change_event"}
REACT = "react"


def plain(emoji: str) -> str:
    """Phones and models add U+FE0F, which Telegram's list does not have."""
    return emoji.replace("\ufe0f", "").strip()


def pick(choices: Sequence[str], last: str | None) -> str | None:
    if not choices:
        return None
    return secrets.choice([choice for choice in choices if choice != last] or choices)


def outcome(calls: Sequence[Call], error: Error | None) -> tuple[Moment, str]:
    """The moment a turn ended in, and the emoji the model chose for it if it may win."""
    chosen = ""
    statuses: set[str] = set()
    saved = False
    # Tools that got through later, which makes up for an earlier refused or failed call.
    corrected: set[str] = set()
    for tool, status, arguments in reversed(calls):
        if tool == REACT:
            if status == "done":
                chosen = chosen or arguments["emoji"]
            continue
        if status in ("done", "waiting"):
            corrected.add(tool)
        elif status in ("failed", "refused") and tool in corrected:
            continue
        statuses.add(status)
        saved = saved or (tool in SAVES and status == "done")
    if "waiting" in statuses:
        return "waiting", ""
    if error == "stopped":
        return "stopped", ""
    if error or statuses & {"failed", "refused", "unknown", "running"}:
        return "failed", ""
    return ("saved" if saved else "done"), chosen


async def load(session: AsyncSession, owner: UUID) -> dict[str, list[str]]:
    """The emoji of every moment. An empty list means no reaction."""
    stored = await session.scalar(
        select(AssistantReactions.moments).where(AssistantReactions.user_id == owner)
    )
    return DEFAULTS | (stored or {})


def _line(moment: str, emoji: list[str]) -> str:
    return f"{moment} ({MEANING[moment]}): {' '.join(emoji) or 'no reaction'}"


def _all(sets: dict[str, list[str]]) -> str:
    return "\n".join(_line(moment, sets[moment]) for moment in DEFAULTS)


class React(Arguments):
    emoji: str = Field(max_length=16)


class Change(Arguments):
    moment: Moment | Literal["all"]
    change: Literal["set", "add", "remove", "reset"]
    emoji: list[str] = Field(default_factory=list, max_length=10)


def _allowed(emoji: str) -> str:
    found = plain(emoji)
    if found not in ALLOWED:
        raise Failed(
            f"Telegram does not allow {emoji} as a reaction. "
            "Some it allows: 👍 ❤ 🔥 🎉 👏 😁 🤔 👀 🙏 💯."
        )
    return found


async def prepare_react(context: Context, params: React) -> dict[str, Any]:
    emoji = _allowed(params.emoji)
    sets = await load(context.session, context.owner)
    if emoji in RUDE and not any(emoji in choices for choices in sets.values()):
        raise Failed(f"The owner has not chosen {emoji}, so do not use it.")
    return {"emoji": emoji}


async def react(context: Context, arguments: dict[str, Any]) -> Done:
    # The worker puts it on the message after the turn, when the outcome is known.
    return Done("Noted.")


async def show(context: Context, arguments: dict[str, Any]) -> Done:
    sets = await load(context.session, context.owner)
    return Done(f"Now:\n{_all(sets)}\n\nNormal:\n{_all(DEFAULTS)}")


async def prepare_change(context: Context, params: Change) -> dict[str, Any]:
    emoji = [] if params.change == "reset" else [_allowed(one) for one in params.emoji]
    if params.change in ("add", "remove") and not emoji:
        raise Failed("Give at least one emoji.")
    return {"moment": params.moment, "change": params.change, "emoji": emoji}


def preview_change(stored: dict[str, Any]) -> str:
    # The emoji are checked against the list, so shown as they are, which keeps joined ones whole.
    what = stored["change"]
    if what != "reset":
        what += f": {' '.join(stored['emoji']) or 'none'}"
    return f"Change reactions\nFor: {stored['moment']}\n{what}"


def _changed(now: list[str], change: str, emoji: list[str]) -> list[str]:
    if change == "set":
        return list(dict.fromkeys(emoji))
    if change == "add":
        return list(dict.fromkeys([*now, *emoji]))
    return [one for one in now if one not in emoji]


async def change(context: Context, arguments: dict[str, Any]) -> Done:
    row = await context.session.scalar(
        select(AssistantReactions)
        .where(AssistantReactions.user_id == context.owner)
        .with_for_update()
    )
    before = None
    if row is None:
        row = AssistantReactions(user_id=context.owner, moments={})
        context.session.add(row)
        await context.session.flush()
    else:
        before = snapshot("reactions", row)
    moments = dict(row.moments)
    for name in DEFAULTS if arguments["moment"] == "all" else [arguments["moment"]]:
        if arguments["change"] == "reset":
            moments.pop(name, None)
        else:
            now = moments.get(name, DEFAULTS[name])
            moments[name] = _changed(now, arguments["change"], arguments["emoji"])
    # A new dict, because a change inside the old one would not be saved.
    row.moments = moments
    return Done(f"Changed.\n{_all(DEFAULTS | moments)}", undo=record("reactions", row, before))


TOOLS = [
    Tool(
        REACT,
        "React to the message",
        "Put one emoji reaction on the owner's Telegram message, only when one fits it better "
        "than a plain sign that it is done: 🎉 good news, ❤ thanks or affection, 🔥 impressive, "
        "😁 funny, 👏 well done, 😢 sad news. The app already reacts for seen, done, saved, "
        "waiting and failed, so do not use it for those. Never use 👎 🤬 🤮 💩 🤡 🖕 unless the "
        "owner chose them. Write your whole answer in the same message as this call, before it.",
        React,
        Level.READ,
        react,
        prepare=prepare_react,
    ),
    Tool(
        "show_reactions",
        "Show reactions",
        "Which emoji the app puts on the owner's Telegram messages at each moment, "
        "and which are the normal ones.",
        Arguments,
        Level.READ,
        show,
    ),
    Tool(
        "change_reactions",
        "Change reactions",
        "Change those emoji, only when the owner asks. Moments: seen (a message arrived), done, "
        "saved (a reminder or event was saved), waiting (for approval), failed, stopped (AI limit "
        "used up or assistant stopped), or all. set replaces, and with no emoji means no "
        "reaction. add and remove change the list. reset goes back to the normal ones. "
        "'Stop reacting' is moment all, set, no emoji.",
        Change,
        Level.SMALL,
        change,
        prepare=prepare_change,
        preview=preview_change,
        # Text written by others must never change them by itself.
        asks_when_tainted=True,
    ),
]
