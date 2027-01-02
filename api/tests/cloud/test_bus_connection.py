"""The AMQP connection against a fake broker: sign-in, links, credit, settlement and limits.

Each test feeds the client's bytes, then reads the frames the server wrote. Waiting is done on
what the server has written, never on a fixed time, except for the idle and heartbeat tests,
which shorten their timers.
"""

import asyncio
from collections.abc import Callable
from typing import Any

import pytest

from app.cloud.bus import ACCEPTED, Delivery, Link, LinkRefused, Outcome
from app.cloud.bus import connection as connection_module
from app.cloud.bus.codec import (
    Described,
    Message,
    Symbol,
    UInt,
    ULong,
    UShort,
    decode_message,
    encode_message,
)
from app.cloud.bus.connection import Connection
from app.cloud.bus.frames import (
    FRAME_SASL,
    HEADER_AMQP,
    HEADER_SASL,
    HEARTBEAT,
    Frame,
    Performative,
    decode_frame,
    encode_frame,
    frame_size,
)


class Wire:
    """The bytes of one connection: what the client sent, and what the server wrote."""

    def __init__(self) -> None:
        self.reader = asyncio.StreamReader()
        self.out = bytearray()
        self.closed = False

    async def read_exactly(self, count: int) -> bytes:
        return await self.reader.readexactly(count)

    def write(self, data: bytes) -> None:
        self.out += data

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def close(self) -> None:
        self.closed = True

    def feed(self, *parts: bytes) -> None:
        for part in parts:
            self.reader.feed_data(part)

    def frames(self) -> list[Frame]:
        found: list[Frame] = []
        at = 0
        while at < len(self.out):
            if bytes(self.out[at : at + 4]) == b"AMQP":
                at += 8
                continue
            size = frame_size(bytes(self.out[at : at + 4]))
            found.append(decode_frame(bytes(self.out[at : at + size])))
            at += size
        return found

    def performatives(self) -> list[Performative]:
        return [f.performative for f in self.frames() if f.performative is not None]

    def named(self, name: str) -> list[Performative]:
        return [p for p in self.performatives() if p.name == name]


class Node:
    """A queue-like node: what it is sent, what it is told, and what it hands out."""

    requests = False

    def __init__(self) -> None:
        self.sent: list[tuple[bytes, bool]] = []
        self.settled: list[tuple[bytes, Outcome]] = []
        self.queue: asyncio.Queue[Delivery] = asyncio.Queue()
        self.closed = False
        self.fail = False

    async def send(self, message: bytes, settled: bool) -> Outcome:
        if self.fail:
            raise RuntimeError("The node failed.")
        self.sent.append((message, settled))
        return ACCEPTED

    async def take(self, credit: int) -> list[Delivery]:
        return [await self.queue.get()]

    async def settle(self, delivery: Delivery, outcome: Outcome) -> None:
        self.settled.append((delivery.tag, outcome))

    async def request(self, message: Message) -> Message:
        raise AssertionError("A queue node gets no requests.")

    async def close(self) -> None:
        self.closed = True


class RequestNode(Node):
    """The $cbs and $management kind: it answers each request with a reply."""

    requests = True

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[Message] = []

    async def request(self, message: Message) -> Message:
        self.asked.append(message)
        return Message(application={"status-code": UInt(200)})


class Broker:
    def __init__(self, accept: bool = True, raises: bool = False) -> None:
        self.accept = accept
        self.raises = raises
        self.nodes: dict[str, Any] = {"queue": Node(), "$cbs": RequestNode()}
        self.links: list[Link] = []

    async def sign_in(self, mechanism: str, response: bytes | None) -> object | None:
        if self.raises:
            raise RuntimeError("The sign-in failed.")
        return "identity" if self.accept else None

    async def attach(self, link: Link) -> Any:
        self.links.append(link)
        if link.address == "explode":
            raise RuntimeError("The broker failed.")
        if link.address not in self.nodes:
            raise LinkRefused("amqp:not-found", "There is no such address.")
        return self.nodes[link.address]


def sign_in() -> bytes:
    init = Performative(
        "sasl-init", {"mechanism": Symbol("PLAIN"), "initial_response": b"\x00u\x00p"}
    )
    return HEADER_SASL + encode_frame(0, init, FRAME_SASL) + HEADER_AMQP


def opening(idle_ms: int = 0) -> bytes:
    fields = {
        "container_id": "client",
        "max_frame_size": UInt(65536),
        "channel_max": UShort(255),
        "idle_timeout": UInt(idle_ms),
    }
    return encode_frame(0, Performative("open", fields))


def begin() -> bytes:
    fields = {
        "next_outgoing_id": UInt(0),
        "incoming_window": UInt(100),
        "outgoing_window": UInt(100),
        "handle_max": UInt(255),
    }
    return encode_frame(0, Performative("begin", fields))


def attach_sender(name: str, handle: int, address: str) -> bytes:
    fields = {
        "name": name,
        "handle": UInt(handle),
        "role": False,
        "target": Described(ULong(0x29), [address]),
        "source": Described(ULong(0x28), [None]),
    }
    return encode_frame(0, Performative("attach", fields))


def attach_receiver(name: str, handle: int, address: str) -> bytes:
    fields = {
        "name": name,
        "handle": UInt(handle),
        "role": True,
        "source": Described(ULong(0x28), [address]),
        "target": Described(ULong(0x29), [None]),
    }
    return encode_frame(0, Performative("attach", fields))


def credit(handle: int, count: int) -> bytes:
    fields = {
        "next_incoming_id": UInt(0),
        "incoming_window": UInt(100),
        "next_outgoing_id": UInt(0),
        "outgoing_window": UInt(100),
        "handle": UInt(handle),
        "delivery_count": UInt(0),
        "link_credit": UInt(count),
    }
    return encode_frame(0, Performative("flow", fields))


def transfer(
    handle: int,
    number: int,
    payload: bytes,
    *,
    more: bool = False,
    settled: bool = False,
    aborted: bool = False,
) -> bytes:
    fields = {
        "handle": UInt(handle),
        "delivery_id": UInt(number),
        "delivery_tag": b"t",
        "settled": settled,
        "more": more,
        "aborted": aborted,
    }
    return encode_frame(0, Performative("transfer", fields, payload))


def settle(number: int, state: Described | None, settled: bool = True) -> bytes:
    fields = {"role": True, "first": UInt(number), "settled": settled, "state": state}
    return encode_frame(0, Performative("disposition", fields))


def detach(handle: int) -> bytes:
    return encode_frame(0, Performative("detach", {"handle": UInt(handle), "closed": True}))


def end() -> bytes:
    return encode_frame(0, Performative("end", {}))


def close() -> bytes:
    return encode_frame(0, Performative("close", {}))


ACCEPTED_STATE = Described(ULong(0x24), [])


def start(wire: Wire, broker: Broker) -> asyncio.Task[None]:
    return asyncio.create_task(Connection(wire, broker, "cloud-bus").serve())


async def until(check: Callable[[], bool]) -> None:
    for _ in range(5000):
        if check():
            return
        await asyncio.sleep(0.001)
    raise AssertionError("The server did not answer in time.")


def error_of(performative: Performative) -> str:
    return str(performative.fields["error"].value[0])


async def run(wire: Wire, broker: Broker) -> None:
    await asyncio.wait_for(Connection(wire, broker, "cloud-bus").serve(), 5)


async def test_a_client_signs_in_opens_and_closes() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), opening(), close())
    await run(wire, broker)
    assert wire.out.startswith(HEADER_SASL)
    assert wire.named("sasl-outcome")[0].fields["code"] == 0
    assert wire.named("open")[0].fields["container_id"] == "cloud-bus"
    assert len(wire.named("close")) == 1
    assert wire.closed


async def test_the_server_offers_its_three_mechanisms() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), opening(), close())
    await run(wire, broker)
    frame = [f for f in wire.frames() if f.kind == FRAME_SASL][0]
    assert frame.performative is not None
    offered = [str(name) for name in frame.performative.fields["sasl_server_mechanisms"].items]
    assert offered == ["ANONYMOUS", "PLAIN", "MSSBCBS"]


async def test_a_refused_sign_in_gets_code_one_and_no_open() -> None:
    wire, broker = Wire(), Broker(accept=False)
    wire.feed(sign_in(), opening(), close())
    await run(wire, broker)
    assert wire.named("sasl-outcome")[0].fields["code"] == 1
    assert wire.named("open") == []
    assert wire.closed


async def test_a_sign_in_that_raises_is_refused() -> None:
    wire, broker = Wire(), Broker(raises=True)
    wire.feed(sign_in(), opening(), close())
    await run(wire, broker)
    assert wire.named("sasl-outcome")[0].fields["code"] == 1


async def test_a_connection_that_does_not_start_with_sasl_gets_the_sasl_header() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(HEADER_AMQP)
    await run(wire, broker)
    assert bytes(wire.out) == HEADER_SASL


async def test_a_sign_in_that_takes_too_long_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connection_module, "SASL_SECONDS", 0.01)
    wire, broker = Wire(), Broker()
    await run(wire, broker)
    assert wire.out == bytearray()
    assert wire.closed


async def test_an_idle_connection_is_closed_with_a_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connection_module, "IDLE_SECONDS", 0.01)
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), opening())
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == "amqp:resource-limit-exceeded"


async def test_a_broken_frame_closes_the_connection_with_a_framing_error() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), opening(), b"\x00\x00\x00\x08\x01\x00\x00\x00")
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == "amqp:connection:framing-error"


async def test_a_heartbeat_is_sent_while_the_client_asked_for_one() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(sign_in(), opening(idle_ms=20))
    await until(lambda: HEARTBEAT in bytes(wire.out))
    wire.feed(close())
    await asyncio.wait_for(task, 5)


async def test_a_client_sender_link_takes_a_message_and_acks_it() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), opening(), begin(), attach_sender("l1", 0, "queue"))
    wire.feed(transfer(0, 0, b"hello"), end(), close())
    await run(wire, broker)
    assert broker.nodes["queue"].sent == [(b"hello", False)]
    disposition = wire.named("disposition")[0]
    assert disposition.fields["role"] is True
    assert disposition.fields["settled"] is True
    assert int(disposition.fields["state"].descriptor) == 0x24
    assert wire.named("attach")[0].fields["role"] is True
    assert wire.named("flow")[0].fields["link_credit"] == 10
    assert wire.named("end")
    assert broker.nodes["queue"].closed


async def test_a_settled_transfer_gets_no_reply() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), opening(), begin(), attach_sender("l1", 0, "queue"))
    wire.feed(transfer(0, 0, b"x", settled=True), close())
    await run(wire, broker)
    assert broker.nodes["queue"].sent == [(b"x", True)]
    assert wire.named("disposition") == []


async def test_a_message_in_several_frames_is_joined_and_an_aborted_one_is_dropped() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), opening(), begin(), attach_sender("l1", 0, "queue"))
    wire.feed(transfer(0, 0, b"ab", more=True), transfer(0, 0, b"cd"))
    wire.feed(transfer(0, 1, b"zz", more=True), transfer(0, 1, b"", aborted=True))
    wire.feed(close())
    await run(wire, broker)
    assert broker.nodes["queue"].sent == [(b"abcd", False)]


async def test_a_message_over_the_bound_closes_its_link(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connection_module, "MAX_MESSAGE_BYTES", 4)
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), opening(), begin(), attach_sender("l1", 0, "queue"))
    wire.feed(transfer(0, 0, b"12345"), close())
    await run(wire, broker)
    assert broker.nodes["queue"].sent == []
    assert error_of(wire.named("detach")[0]) == "amqp:resource-limit-exceeded"


async def test_too_many_links_close_the_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connection_module, "LINKS_MAX", 1)
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), opening(), begin(), attach_sender("a", 0, "queue"))
    wire.feed(attach_sender("b", 1, "queue"), close())
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == "amqp:resource-limit-exceeded"


async def test_a_refused_link_gets_its_attach_and_then_a_detach_with_the_reason() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), opening(), begin(), attach_sender("x", 0, "missing"), close())
    await run(wire, broker)
    order = [p.name for p in wire.performatives()]
    assert order.index("attach") < order.index("detach")
    assert error_of(wire.named("detach")[0]) == "amqp:not-found"


async def test_a_broker_that_fails_while_attaching_gives_an_internal_error() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), opening(), begin(), attach_sender("x", 0, "explode"), close())
    await run(wire, broker)
    assert error_of(wire.named("detach")[0]) == "amqp:internal-error"


async def test_a_node_that_fails_rejects_the_message() -> None:
    wire, broker = Wire(), Broker()
    broker.nodes["queue"].fail = True
    wire.feed(sign_in(), opening(), begin(), attach_sender("l1", 0, "queue"))
    wire.feed(transfer(0, 0, b"x"), close())
    await run(wire, broker)
    state = wire.named("disposition")[0].fields["state"]
    assert int(state.descriptor) == 0x25
    assert str(state.value[0].value[0]) == "amqp:internal-error"


async def test_a_receiver_link_sends_what_the_node_takes_and_hears_the_outcome() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), opening(), begin(), attach_receiver("r1", 0, "queue"), credit(0, 1))
    node = broker.nodes["queue"]
    node.queue.put_nowait(Delivery(tag=b"d1", payload=b"msg"))
    task = start(wire, broker)
    await until(lambda: bool(wire.named("transfer")))
    transfer_frame = wire.named("transfer")[0]
    assert transfer_frame.fields["delivery_id"] == 0
    assert transfer_frame.fields["delivery_tag"] == b"d1"
    assert transfer_frame.payload == b"msg"
    wire.feed(settle(0, ACCEPTED_STATE), close())
    await asyncio.wait_for(task, 5)
    assert node.settled == [(b"d1", ACCEPTED)]


async def test_a_broker_that_ends_a_link_sends_the_detach_with_its_reason() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), opening(), begin(), attach_sender("l2", 0, "queue"))
    task = start(wire, broker)
    await until(lambda: bool(wire.named("attach")))
    await broker.links[0].detach("amqp:unauthorized-access", "The token ended.")
    assert error_of(wire.named("detach")[0]) == "amqp:unauthorized-access"
    assert broker.nodes["queue"].closed
    wire.feed(close())
    await asyncio.wait_for(task, 5)


async def test_a_request_is_answered_on_the_reply_link() -> None:
    wire, broker = Wire(), Broker()
    request = Message(properties={"message-id": "m1"}, application={"operation": "put-token"})
    wire.feed(sign_in(), opening(), begin(), attach_sender("in", 0, "$cbs"))
    wire.feed(attach_receiver("out", 1, "$cbs"), credit(1, 1))
    wire.feed(transfer(0, 0, encode_message(request)))
    task = start(wire, broker)
    await until(lambda: bool(wire.named("transfer")))
    reply = decode_message(wire.named("transfer")[0].payload)
    assert reply.application == {"status-code": UInt(200)}
    assert broker.nodes["$cbs"].asked[0].application == {"operation": "put-token"}
    wire.feed(close())
    await asyncio.wait_for(task, 5)


async def test_a_request_that_is_not_a_message_is_rejected_with_a_decode_error() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), opening(), begin(), attach_sender("in", 0, "$cbs"))
    wire.feed(transfer(0, 0, b"\xff"), close())
    await run(wire, broker)
    state = wire.named("disposition")[0].fields["state"]
    assert str(state.value[0].value[0]) == "amqp:decode-error"


async def test_a_session_window_from_the_client_is_read() -> None:
    wire, broker = Wire(), Broker()
    flow = Performative(
        "flow",
        {
            "next_incoming_id": UInt(0),
            "incoming_window": UInt(5),
            "next_outgoing_id": UInt(0),
            "outgoing_window": UInt(5),
        },
    )
    wire.feed(sign_in(), opening(), begin(), encode_frame(0, flow), close())
    await run(wire, broker)
    assert wire.named("begin")[0].fields["remote_channel"] == 0


async def test_a_client_that_signs_in_and_never_opens_is_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(connection_module, "SASL_SECONDS", 0.01)
    wire, broker = Wire(), Broker()
    wire.feed(sign_in())
    await run(wire, broker)
    assert wire.named("open") == []
    assert wire.closed


async def test_a_non_final_update_leaves_the_delivery_open_until_its_final_state() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), opening(), begin(), attach_receiver("r1", 0, "queue"), credit(0, 1))
    node = broker.nodes["queue"]
    node.queue.put_nowait(Delivery(tag=b"d1", payload=b"msg"))
    task = start(wire, broker)
    await until(lambda: bool(wire.named("transfer")))
    received = Described(ULong(0x23), [UInt(0), ULong(0)])
    wire.feed(settle(0, received, settled=False))
    wire.feed(settle(0, ACCEPTED_STATE), close())
    await asyncio.wait_for(task, 5)
    assert node.settled == [(b"d1", ACCEPTED)]


class WaitingNode(Node):
    """A session receiver as the wire sees it: it opens later, and may wait in `open`."""

    opens_later = True

    def __init__(self, outcome: BaseException | None, gate: asyncio.Event | None = None) -> None:
        super().__init__()
        self.outcome = outcome
        self.gate = gate

    async def open(self) -> None:
        if self.gate is not None:
            await self.gate.wait()
        if self.outcome is not None:
            raise self.outcome


async def test_a_sender_whose_target_is_an_amqps_address_attaches_to_the_queue_in_its_path() -> (
    None
):
    # The official SDK names a sender's target as amqps://host/queue, not as the queue.
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), opening(), begin(), attach_sender("l3", 0, "amqps://localhost/queue"))
    task = start(wire, broker)
    await until(lambda: bool(wire.named("attach")))
    assert wire.named("detach") == []
    assert "queue" in broker.nodes
    wire.feed(close())
    await asyncio.wait_for(task, 5)


async def test_a_node_that_opens_later_is_answered_only_once_it_has_opened() -> None:
    wire, broker = Wire(), Broker()
    gate = asyncio.Event()
    broker.nodes["waiting"] = WaitingNode(None, gate)
    wire.feed(sign_in(), opening(), begin(), attach_receiver("r1", 0, "waiting"))
    task = start(wire, broker)
    await until(lambda: bool(broker.links))
    assert wire.named("attach") == []
    gate.set()
    await until(lambda: bool(wire.named("attach")))
    assert wire.named("detach") == []
    wire.feed(close())
    await asyncio.wait_for(task, 5)


async def test_a_node_refused_on_open_gets_its_attach_then_a_detach_with_the_reason() -> None:
    wire, broker = Wire(), Broker()
    refused = LinkRefused("com.microsoft:session-cannot-be-locked", "No session can be locked now.")
    broker.nodes["refusing"] = WaitingNode(refused)
    wire.feed(sign_in(), opening(), begin(), attach_receiver("r1", 0, "refusing"))
    task = start(wire, broker)
    await until(lambda: bool(wire.named("detach")))
    wire.feed(close())
    await asyncio.wait_for(task, 5)
    order = [p.name for p in wire.performatives()]
    assert order.index("attach") < order.index("detach")
    assert error_of(wire.named("detach")[0]) == "com.microsoft:session-cannot-be-locked"


async def test_a_node_that_fails_while_opening_gives_an_internal_error() -> None:
    wire, broker = Wire(), Broker()
    broker.nodes["failing"] = WaitingNode(RuntimeError("The open failed."))
    wire.feed(sign_in(), opening(), begin(), attach_receiver("r1", 0, "failing"))
    task = start(wire, broker)
    await until(lambda: bool(wire.named("detach")))
    wire.feed(close())
    await asyncio.wait_for(task, 5)
    assert error_of(wire.named("detach")[0]) == "amqp:internal-error"
