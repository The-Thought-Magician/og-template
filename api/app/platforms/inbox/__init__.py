"""Receiving email. A platform file has PLATFORM and `connect(http) -> Source`.

The platform is asked for mail, never the other way round, so this runs without open ports.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

from app.platforms import PlatformError


@dataclass(frozen=True)
class Received:
    id: str
    recipients: list[str]
    raw: bytes


class Unfetchable(PlatformError):
    """This one message can never be fetched, so asking again is pointless."""


class Source(Protocol):
    def pages(self) -> AsyncIterator[list[str]]:
        """Ids of every message the platform still has, newest first, a page at a time."""
        ...

    async def fetch(self, message_id: str) -> Received:
        """The message with its original bytes. Raises PlatformError or Unfetchable."""
        ...
