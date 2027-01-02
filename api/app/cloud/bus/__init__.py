"""Our own Azure Service Bus: the line between the wire and the broker.

The wire part (codec, frames, connection, listener) reads AMQP 1.0 from a socket and calls a
Broker. The broker part decides what each address does. Nothing else crosses the line.

- `Broker.sign_in(mechanism, response)` returns an identity object, or None when the sign-in
  is refused. The identity is kept on the peer; the broker fills it in, for example after a
  $cbs put-token.
- `Broker.attach(link)` returns the Node for one link, or raises `LinkRefused`.
  A link is one attached sender or receiver on a session. A session accept (a filter with
  `com.microsoft:session-filter`) is made by the node's `open`, which may wait for a free
  session. The wire calls it in its own task when the node's `opens_later` is true, and the
  node keeps what it accepted.
- `Node.send(message, settled)` takes a message the client sent. `message` is the encoded
  AMQP message as it came, and the Outcome goes back to the client.
- `Node.send_batch(messages, settled)` takes the messages of one batch, each as it was sent.
  It is all or nothing.
- `Node.take(credit)` waits until there are messages for a receiving link, then returns up to
  `credit` Deliveries. The wire sends them and counts the credit.
- `Node.poll(credit)` is `take` without the wait: what is ready now. The wire uses it for a drain.
- `Node.settle(delivery, outcome)` tells the node what the client decided about a delivery.
- `Node.request(message)` answers a request on `$cbs` or `$management`. The reply goes back on
  the receiving link of the same address.
- `Node.close()` is called when the link ends, for any reason.
- `Link.detach(condition, description)` ends the link from the broker side, for example when
  the token that opened it ends.

Example, an echo node that takes back what it is sent:

    class Echo:
        requests = False

        def __init__(self) -> None:
            self.queue: asyncio.Queue[Delivery] = asyncio.Queue()

        async def send(self, message: bytes, settled: bool) -> Outcome:
            await self.queue.put(Delivery(tag=b"1", payload=message))
            return ACCEPTED

        async def send_batch(self, messages: list[bytes], settled: bool) -> Outcome:
            for message in messages:
                await self.send(message, settled)
            return ACCEPTED

        async def take(self, credit: int) -> list[Delivery]:
            return [await self.queue.get()]

        async def poll(self, credit: int) -> list[Delivery]:
            return []

        async def settle(self, delivery: Delivery, outcome: Outcome) -> None:
            return None

        async def request(self, message: Message) -> Message:
            raise LinkRefused("amqp:not-implemented", "Requests are not on this address.")

        async def close(self) -> None:
            return None
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.cloud.bus.codec import Message

__all__ = [
    "ACCEPTED",
    "ABANDON",
    "DEAD_LETTER_CONDITION",
    "DEFER",
    "Broker",
    "Delivery",
    "Link",
    "LinkRefused",
    "Node",
    "Outcome",
    "Peer",
    "RELEASED",
    "Message",
]

# The error condition the client sends with a dead-letter settlement.
DEAD_LETTER_CONDITION = "com.microsoft:dead-letter"


@dataclass(frozen=True)
class Outcome:
    """What happened to a delivery: accepted, released, rejected, modified or declared.

    - condition, description and info only mean something for a rejection. info is the error's
      info map, which carries the dead letter reason and its description.
    - failed and undeliverable only mean something for a modified delivery: failed alone is an
      abandon, and failed with undeliverable is a defer.
    - changes are the message annotations a modified delivery carries: property changes that
      the node applies to the message.
    - txn is the transaction the outcome belongs to, or empty when it is outside one.
      A declared outcome carries the new transaction id in txn.
    """

    state: str
    condition: str = ""
    description: str = ""
    failed: bool = False
    undeliverable: bool = False
    changes: dict[str, Any] = field(default_factory=dict)
    info: dict[str, Any] = field(default_factory=dict)
    txn: bytes = b""


ACCEPTED = Outcome("accepted")
RELEASED = Outcome("released")
# What the client sends for an abandon and for a defer.
ABANDON = Outcome("modified", failed=True)
DEFER = Outcome("modified", failed=True, undeliverable=True)


@dataclass(eq=False)
class Delivery:
    """One message on its way to a client. number is set by the wire when it is sent."""

    tag: bytes
    payload: bytes
    number: int = -1


class LinkRefused(Exception):
    """The broker refuses a link. condition is an AMQP error name, such as amqp:not-found."""

    def __init__(self, condition: str, description: str = "") -> None:
        super().__init__(description or condition)
        self.condition = condition
        self.description = description


@dataclass(eq=False)
class Peer:
    """The client end of a connection. The broker stores its sign-in identity here."""

    identity: object = None
    mechanism: str = ""


@dataclass(eq=False)
class Link:
    """One attached link as the broker sees it.

    role is "send" when the client sends to the node, and "receive" when the client receives.
    filters are the filter map of the client's source, such as a subscription's rules.
    snd_settle_mode is 1 when the client's receiver takes messages settled (receive and
    delete). rcv_settle_mode is 1 for second mode, where the client settles after we do.
    """

    name: str
    address: str
    role: str
    filters: dict[str, Any]
    peer: Peer
    snd_settle_mode: int = 2
    rcv_settle_mode: int = 0
    _close: Callable[[str, str], Awaitable[None]] | None = field(default=None, repr=False)

    async def detach(self, condition: str = "", description: str = "") -> None:
        """Ends this link from the broker side. Calling it again does nothing."""
        if self._close is not None:
            await self._close(condition, description)


class Node(Protocol):
    """The broker's object for one link. Queues and subscriptions use send, send_batch, take,
    poll and settle.

    $cbs and $management set requests to True and use request instead of send and take.
    A session receiver has `opens_later` set, and `open` locks its session before the wire
    answers the attach.
    """

    requests: bool

    async def send(self, message: bytes, settled: bool) -> Outcome: ...

    async def send_batch(self, messages: list[bytes], settled: bool) -> Outcome: ...

    async def take(self, credit: int) -> list[Delivery]: ...

    async def poll(self, credit: int) -> list[Delivery]: ...

    async def settle(self, delivery: Delivery, outcome: Outcome) -> None: ...

    async def request(self, message: Message) -> Message: ...

    async def close(self) -> None: ...


class Broker(Protocol):
    """The broker as the wire sees it."""

    async def sign_in(self, mechanism: str, response: bytes | None) -> object | None: ...

    async def attach(self, link: Link) -> Node: ...
