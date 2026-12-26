"""Push notifications. A platform file has PLATFORM and `connect(http) -> Pusher`.

web_push.py is our own, to a browser's push service. It has no PLATFORM, as it is not one.
"""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Notification:
    # What the platform calls one device or user: a token, a user id, a topic, or for
    # Web Push the browser's subscription as JSON.
    to: str
    title: str
    text: str
    link: str


class Pusher(Protocol):
    async def send(self, notification: Notification) -> None:
        """Raises PlatformError when the platform did not accept it."""
        ...
