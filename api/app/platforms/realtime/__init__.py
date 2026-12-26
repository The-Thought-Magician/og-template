"""Live updates. A platform file has PLATFORM and `connect(http) -> Realtime`.

The server publishes a short event to a channel, and browsers listening to it read again.
The browser half of a platform is the file of the same name in web/lib/live/.
Every platform does the Realtime part. The other Protocols are optional: a platform that lacks
one does not define its methods.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class Message:
    channel: str
    event: str
    data: Mapping[str, str]


@dataclass(frozen=True)
class Member:
    """Who a presence channel shows to its other members."""

    user_id: str
    info: Mapping[str, str]


@dataclass(frozen=True)
class State:
    occupied: bool
    users: int | None = None
    """The members of a presence channel. None for other channels."""


@dataclass(frozen=True)
class WebhookEvent:
    name: str
    channel: str


class WebhookError(Exception):
    """The webhook was not signed with our secret, or cannot be read."""


class Realtime(Protocol):
    """Every call that reaches the platform raises PlatformError when it fails."""

    def user_channel(self, user_id: str) -> str:
        """The private channel of one user, in the platform's way of naming."""
        ...

    async def connection(self, channel: str) -> dict[str, str]:
        """What the browser needs to listen to this channel and no other. Never a secret key.

        `client` names the browser half. Ask again for every new connection: a token expires.
        """
        ...

    async def publish(self, channel: str, event: str, data: Mapping[str, str]) -> None: ...

    async def publish_many(self, messages: Sequence[Message]) -> None: ...


@runtime_checkable
class SignedSubscriptions(Protocol):
    """For platforms where the browser connects first and then asks us to sign for a channel."""

    def sign(self, socket_id: str, channel: str, member: Member | None = None) -> dict[str, str]:
        """`member` is for a presence channel. Only the caller knows who may have which channel."""
        ...


@runtime_checkable
class ChannelState(Protocol):
    async def state(self, channel: str) -> State: ...


@runtime_checkable
class Webhooks(Protocol):
    def check_webhook(self, body: bytes, headers: Mapping[str, str]) -> list[WebhookEvent]:
        """`headers` must ignore case. Raises WebhookError."""
        ...
