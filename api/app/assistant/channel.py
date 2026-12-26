"""A way for the owner to talk to the assistant outside the web page.

A new channel, such as SMS or calls, is one file with these methods.
"""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True)
class Said:
    sender: int
    text: str
    # Words written by someone else and passed on, which are not the owner's.
    forwarded: bool
    # The message's number in the channel, 0 when there is none to react to.
    message_id: int = 0


@dataclass(frozen=True)
class Voice:
    """A voice note. It is downloaded only after the sender is checked."""

    sender: int
    file_id: str
    seconds: int
    # In bytes, 0 when the channel does not say.
    size: int
    forwarded: bool
    # As in Said.
    message_id: int = 0


@dataclass(frozen=True)
class Pressed:
    """The Approve or Refuse button."""

    sender: int
    action_id: UUID
    approve: bool
    reply_id: str


Event = Said | Voice | Pressed | None


class Channel(Protocol):
    async def receive(self, offset: int) -> list[tuple[int, Event]]:
        """Waits for what is new from `offset` on. Each comes with its number."""
        ...

    async def send(self, recipient: int, text: str, approval: UUID | None) -> None:
        """With `approval`, the message has Approve and Refuse buttons."""
        ...

    async def fetch(self, file_id: str, limit: int) -> bytes:
        """The audio of a voice note. More than `limit` bytes is a PlatformError "too_big"."""
        ...

    async def answer(self, reply_id: str, text: str) -> None:
        """Tells the one who pressed a button what happened."""
        ...

    async def react(self, recipient: int, message_id: int, emoji: str) -> None:
        """One emoji on a message, replacing the earlier one. An empty one removes it."""
        ...
