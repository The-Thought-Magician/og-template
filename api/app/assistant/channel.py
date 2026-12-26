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


@dataclass(frozen=True)
class Pressed:
    """The Approve or Refuse button."""

    sender: int
    action_id: UUID
    approve: bool
    reply_id: str


Event = Said | Pressed | None


class Channel(Protocol):
    async def receive(self, offset: int) -> list[tuple[int, Event]]:
        """Waits for what is new from `offset` on. Each comes with its number."""
        ...

    async def send(self, recipient: int, text: str, approval: UUID | None) -> None:
        """With `approval`, the message has Approve and Refuse buttons."""
        ...

    async def answer(self, reply_id: str, text: str) -> None:
        """Tells the one who pressed a button what happened."""
        ...
