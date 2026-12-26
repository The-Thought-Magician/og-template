"""Job queues. A platform file has PLATFORM and `connect(http) -> Queue`.

Only queues a worker can ask for messages. A service that calls the app instead, such as
Google Cloud Tasks or Upstash QStash, cannot honestly offer `receive`.
"""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Received:
    body: str
    # What the platform wants back to finish or retry this delivery.
    receipt: str
    # How often the message has been delivered. 0 when the platform does not say.
    attempts: int


class Queue(Protocol):
    """A message is delivered at least once. Every method raises PlatformError."""

    async def send(self, body: str) -> None: ...

    async def send_many(self, bodies: list[str]) -> None:
        """Some may be sent even when this raises."""
        ...

    async def receive(self, count: int, *, wait: int, hold: int) -> list[Received]:
        """Take up to `count` messages and hide them from others for `hold` seconds.

        May wait up to `wait` seconds for the first one, or return at once.
        """
        ...

    async def finish(self, message: Received) -> None: ...

    async def retry_later(self, message: Received, seconds: int) -> None:
        """Give the message back. A platform may wait longer or shorter than `seconds`."""
        ...
