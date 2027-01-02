"""The AMQP connection's refusals and less common paths, against the fake broker of the connection
tests: a sign-in that goes wrong, a session or link used out of order, credit and drain, a
settlement that names a transaction, batches, and nodes that fail on close, take or settle."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.cloud.bus import ACCEPTED, RELEASED, Delivery, LinkRefused, Outcome
from app.cloud.bus import connection as connection_module
from app.cloud.bus.batch import BATCH_FORMAT
from app.cloud.bus.codec import (
    Described,
    Message,
    Symbol,
    UByte,
    UInt,
    ULong,
    UShort,
    encode_message,
)
from app.cloud.bus.connection import ILLEGAL, INTERNAL, INVALID
from app.cloud.bus.frames import FRAME_SASL, HEADER_SASL, Performative, encode_frame
from tests.cloud.test_bus_connection import (
    Broker,
    Node,
    Wire,
    attach_receiver,
    attach_sender,
    begin,
    close,
    credit,
    detach,
    error_of,
    opening,
    run,
    settle,
    sign_in,
    start,
    transfer,
    until,
)
from tests.cloud.test_bus_messages_wire import coordinator_attach, transfer_of

DECLARE = Described(ULong(0x31), [])
TRANSACTIONAL = 0x34
ACCEPTED_STATE = Described(ULong(0x24), [])
NOT_ALLOWED_CONDITION = "amqp:not-allowed"


class BreakingWire(Wire):
    """A wire that cannot write after a number of writes: the close that follows cannot be sent."""

    def __init__(self, writes: int) -> None:
        super().__init__()
        self.writes = writes

    def write(self, data: bytes) -> None:
        if self.writes <= 0:
            raise ConnectionResetError("The client has gone.")
        self.writes -= 1
        super().write(data)


class TakeNode(Node):
    """A queue-like node that says when a take has started, and has a poll for drains."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = asyncio.Event()

    async def take(self, credit: int) -> list[Delivery]:
        self.entered.set()
        return await super().take(credit)

    async def poll(self, credit: int) -> list[Delivery]:
        return []


class GatedNode(Node):
    """A node whose send waits for the test to let it finish."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def send(self, message: bytes, settled: bool) -> Outcome:
        self.entered.set()
        await self.release.wait()
        return await super().send(message, settled)


class BatchNode(Node):
    def __init__(self) -> None:
        super().__init__()
        self.batches: list[list[bytes]] = []

    async def send_batch(self, messages: list[bytes], settled: bool) -> Outcome:
        self.batches.append(messages)
        return ACCEPTED


class OutcomeNode(Node):
    """A sender node that answers every message with the outcome it was given."""

    def __init__(self, outcome: Outcome) -> None:
        super().__init__()
        self.outcome = outcome

    async def send(self, message: bytes, settled: bool) -> Outcome:
        return self.outcome


class FailingNode(Node):
    """A node that fails in the step the test names: take, close or settle."""

    def __init__(self, step: str, error: Exception) -> None:
        super().__init__()
        self.step = step
        self.error = error

    async def take(self, credit: int) -> list[Delivery]:
        if self.step == "take":
            raise self.error
        return await super().take(credit)

    async def close(self) -> None:
        if self.step == "close":
            raise self.error
        await super().close()

    async def settle(self, delivery: Delivery, outcome: Outcome) -> None:
        if self.step == "settle":
            raise self.error
        await super().settle(delivery, outcome)


class SessionNode(Node):
    """A node that accepted a session: its attach reply names the session and its lock time."""

    accepted_session = ("session-7", 1234)


def handshake() -> bytes:
    return sign_in() + opening()


def attach(
    name: str,
    handle: int,
    *,
    receiver: bool,
    address: str = "queue",
    extra: dict[str, Any] | None = None,
) -> bytes:
    """An attach from the client: a receiver takes from the address, a sender gives to it."""
    fields: dict[str, Any] = {"name": name, "handle": UInt(handle), "role": receiver}
    if receiver:
        fields["source"] = Described(ULong(0x28), [address])
        fields["target"] = Described(ULong(0x29), [None])
    else:
        fields["target"] = Described(ULong(0x29), [address])
        fields["source"] = Described(ULong(0x28), [None])
    fields.update(extra or {})
    return encode_frame(0, Performative("attach", fields))


def flow(
    handle: int | None = None,
    link_credit: int | None = None,
    *,
    window: int | None = None,
    drain: bool = False,
    delivery_count: int = 0,
) -> bytes:
    """A flow from the client. The window fields are sent only when window is given."""
    fields: dict[str, Any] = {
        "handle": None if handle is None else UInt(handle),
        "delivery_count": UInt(delivery_count),
        "link_credit": None if link_credit is None else UInt(link_credit),
        "drain": drain,
    }
    if window is not None:
        fields.update(
            {
                "next_incoming_id": UInt(0),
                "incoming_window": UInt(window),
                "next_outgoing_id": UInt(0),
                "outgoing_window": UInt(100),
            }
        )
    return encode_frame(0, Performative("flow", fields))


def error_or_none(wire: Wire) -> str | None:
    closes = wire.named("close")
    if not closes or closes[0].fields["error"] is None:
        return None
    return error_of(closes[0])


async def wait_for_attach(wire: Wire) -> None:
    await until(lambda: len(wire.named("attach")) >= 1)


async def test_a_sign_in_that_starts_with_a_heartbeat_is_closed_before_open() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(HEADER_SASL, encode_frame(0))
    await run(wire, broker)
    assert wire.named("open") == []
    assert wire.closed


async def test_a_sign_in_that_is_not_a_sasl_init_is_closed() -> None:
    wire, broker = Wire(), Broker()
    outcome = Performative("sasl-outcome", {"code": UByte(0)})
    wire.feed(HEADER_SASL, encode_frame(0, outcome, FRAME_SASL))
    await run(wire, broker)
    assert wire.named("open") == []
    assert wire.closed


async def test_a_sign_in_sent_as_an_amqp_frame_is_closed() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(HEADER_SASL, encode_frame(0, Performative("open", {})))
    await run(wire, broker)
    assert wire.named("sasl-outcome") == []
    assert wire.closed


async def test_a_sign_in_with_a_mechanism_the_server_does_not_offer_is_refused() -> None:
    wire, broker = Wire(), Broker()
    init = Performative("sasl-init", {"mechanism": Symbol("XOAUTH2"), "initial_response": b"x"})
    wire.feed(HEADER_SASL, encode_frame(0, init, FRAME_SASL), close())
    await run(wire, broker)
    assert wire.named("sasl-outcome")[-1].fields["code"] == 1
    assert wire.named("open") == []


async def test_a_sign_in_followed_by_a_bad_amqp_header_is_closed() -> None:
    wire, broker = Wire(), Broker()
    init = Performative(
        "sasl-init", {"mechanism": Symbol("PLAIN"), "initial_response": b"\x00u\x00p"}
    )
    wire.feed(HEADER_SASL, encode_frame(0, init, FRAME_SASL), b"XXXXXXXX")
    await run(wire, broker)
    assert wire.named("sasl-outcome")[0].fields["code"] == 0
    assert wire.named("open") == []
    assert wire.closed


async def test_an_open_with_a_frame_size_below_the_minimum_is_closed() -> None:
    wire, broker = Wire(), Broker()
    small = Performative(
        "open",
        {
            "container_id": "c",
            "max_frame_size": UInt(100),
            "channel_max": UShort(255),
            "idle_timeout": UInt(0),
        },
    )
    wire.feed(sign_in(), encode_frame(0, small))
    await run(wire, broker)
    assert wire.named("open") == []
    assert wire.closed


async def test_a_heartbeat_as_the_first_frame_after_sign_in_is_closed_before_open() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), encode_frame(0))
    await run(wire, broker)
    assert wire.named("open") == []
    assert wire.closed


async def test_a_begin_as_the_first_frame_after_sign_in_is_closed_before_open() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(sign_in(), begin())
    await run(wire, broker)
    assert wire.named("open") == []
    assert wire.closed


async def test_a_heartbeat_in_the_session_is_ignored() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(handshake(), encode_frame(0), close())
    await run(wire, broker)
    assert error_or_none(wire) is None


async def test_a_sasl_frame_after_sign_in_closes_the_connection_with_illegal_state() -> None:
    wire, broker = Wire(), Broker()
    init = Performative("sasl-init", {"mechanism": Symbol("PLAIN"), "initial_response": b""})
    wire.feed(handshake(), encode_frame(0, init, FRAME_SASL))
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == ILLEGAL


async def test_a_second_open_closes_the_connection_with_illegal_state() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(handshake(), opening())
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == ILLEGAL


async def test_a_session_frame_on_a_channel_with_no_session_is_illegal() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(handshake(), credit(0, 1))
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == ILLEGAL


async def test_a_performative_that_is_not_for_a_session_is_illegal() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(
        handshake(), begin(), encode_frame(0, Performative("sasl-outcome", {"code": UByte(0)}))
    )
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == ILLEGAL


async def test_a_second_begin_on_the_same_channel_is_illegal() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(handshake(), begin(), begin())
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == ILLEGAL


async def test_a_begin_on_a_channel_above_the_maximum_is_illegal() -> None:
    wire, broker = Wire(), Broker()
    fields = {
        "next_outgoing_id": UInt(0),
        "incoming_window": UInt(100),
        "outgoing_window": UInt(100),
        "handle_max": UInt(255),
    }
    wire.feed(handshake(), encode_frame(300, Performative("begin", fields)))
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == ILLEGAL


async def test_a_begin_that_names_a_remote_channel_is_refused() -> None:
    wire, broker = Wire(), Broker()
    fields = {
        "remote_channel": UShort(0),
        "next_outgoing_id": UInt(0),
        "incoming_window": UInt(100),
        "outgoing_window": UInt(100),
    }
    wire.feed(handshake(), encode_frame(0, Performative("begin", fields)))
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == ILLEGAL


async def test_a_begin_without_its_next_outgoing_id_is_invalid() -> None:
    wire, broker = Wire(), Broker()
    fields = {"incoming_window": UInt(100), "outgoing_window": UInt(100), "handle_max": UInt(255)}
    wire.feed(handshake(), encode_frame(0, Performative("begin", fields)))
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == INVALID


async def test_a_client_detach_ends_its_link_and_is_answered_with_a_detach() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(handshake(), begin(), attach_sender("a", 0, "queue"), detach(0), close())
    await run(wire, broker)
    assert len(wire.named("detach")) >= 1
    assert error_or_none(wire) is None


async def test_a_detach_for_a_handle_with_no_link_is_invalid() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(handshake(), begin(), detach(9))
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == INVALID


async def test_a_handle_above_the_maximum_is_invalid() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(handshake(), begin(), attach_sender("a", 300, "queue"))
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == INVALID


async def test_a_handle_that_is_already_in_use_is_invalid() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(handshake(), begin(), attach_sender("a", 0, "queue"), attach_sender("b", 0, "queue"))
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == INVALID


async def test_a_receiver_on_the_coordinator_is_refused_with_a_detach() -> None:
    wire, broker = Wire(), Broker()
    coordinator = attach(
        "coordinator", 0, receiver=True, extra={"target": Described(ULong(0x30), [None])}
    )
    wire.feed(handshake(), begin(), coordinator, close())
    await run(wire, broker)
    assert error_of(wire.named("detach")[0]) == NOT_ALLOWED_CONDITION


async def test_a_link_with_no_address_is_refused_with_not_found() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(handshake(), begin(), attach_sender("x", 0, ""), close())
    await run(wire, broker)
    assert error_of(wire.named("detach")[0]) == "amqp:not-found"


async def test_a_link_closed_twice_from_the_broker_side_is_detached_once() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_sender("x", 0, "queue"))
    await wait_for_attach(wire)
    await broker.links[0].detach("amqp:link:detach-forced", "stop")
    await broker.links[0].detach()
    wire.feed(close())
    await asyncio.wait_for(task, 5)
    assert len(wire.named("detach")) == 1


async def test_a_node_that_fails_to_close_is_logged_and_the_connection_goes_on() -> None:
    wire, broker = Wire(), Broker()
    broker.nodes["queue"] = FailingNode("close", RuntimeError("close failed"))
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "queue"))
    await wait_for_attach(wire)
    await broker.links[0].detach()
    wire.feed(close())
    await asyncio.wait_for(task, 5)
    assert len(wire.named("detach")) == 1
    assert error_or_none(wire) is None


@pytest.mark.parametrize(
    ("error", "condition"),
    [
        (LinkRefused("amqp:unauthorized-access", "No access."), "amqp:unauthorized-access"),
        (RuntimeError("take failed"), INTERNAL),
    ],
    ids=["refused", "failed"],
)
async def test_a_take_that_fails_ends_the_link_with_its_reason(
    error: Exception, condition: str
) -> None:
    wire, broker = Wire(), Broker()
    broker.nodes["queue"] = FailingNode("take", error)
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "queue"), credit(0, 1))
    await until(lambda: len(wire.named("detach")) >= 1)
    wire.feed(close())
    await asyncio.wait_for(task, 5)
    assert error_of(wire.named("detach")[-1]) == condition


async def test_a_take_cut_short_by_the_link_closing_leaves_no_error() -> None:
    wire, broker = Wire(), Broker()
    node = TakeNode()
    broker.nodes["queue"] = node
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "queue"), credit(0, 1))
    await asyncio.wait_for(node.entered.wait(), 5)
    await broker.links[0].detach()
    wire.feed(close())
    await asyncio.wait_for(task, 5)
    assert error_or_none(wire) is None


async def test_a_drain_cuts_a_waiting_take_short_and_gives_back_the_credit() -> None:
    wire, broker = Wire(), Broker()
    node = TakeNode()
    broker.nodes["queue"] = node
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "queue"), credit(0, 2))
    await asyncio.wait_for(node.entered.wait(), 5)
    wire.feed(flow(0, 2, drain=True))
    await until(lambda: any(p.fields["link_credit"] == 0 for p in wire.named("flow")))
    wire.feed(close())
    await asyncio.wait_for(task, 5)
    drained = [p for p in wire.named("flow") if p.fields["link_credit"] == 0]
    assert drained[-1].fields["delivery_count"] == 2
    assert error_or_none(wire) is None


async def test_a_drain_with_no_credit_sends_no_messages_and_gives_back_nothing() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "queue"), flow(0, 0, drain=True))
    await until(lambda: len(wire.named("flow")) >= 1)
    wire.feed(close())
    await asyncio.wait_for(task, 5)
    assert wire.named("flow")[-1].fields["link_credit"] == 0
    assert wire.named("transfer") == []


async def test_a_flow_without_window_fields_still_grants_credit() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "queue"))
    broker.nodes["queue"].queue.put_nowait(
        Delivery(tag=b"d", payload=encode_message(Message(value="m")))
    )
    wire.feed(flow(0, 1))
    await until(lambda: len(wire.named("transfer")) >= 1)
    wire.feed(close())
    await asyncio.wait_for(task, 5)
    assert error_or_none(wire) is None


async def test_a_flow_for_a_handle_with_no_link_is_invalid() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(handshake(), begin(), flow(7, 1, window=100))
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == INVALID


async def test_a_flow_on_a_sending_link_is_ignored() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(handshake(), begin(), attach_sender("s", 0, "queue"), flow(0, 1), close())
    await run(wire, broker)
    assert error_or_none(wire) is None


async def test_a_flow_with_no_credit_on_a_receiver_stops_the_pump_from_serving() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "queue"))
    broker.nodes["queue"].queue.put_nowait(
        Delivery(tag=b"d", payload=encode_message(Message(value="m")))
    )
    wire.feed(credit(0, 0))
    await asyncio.sleep(0.01)
    wire.feed(close())
    await asyncio.wait_for(task, 5)
    assert wire.named("transfer") == []
    assert error_or_none(wire) is None


async def test_credit_that_comes_back_to_zero_while_the_window_is_shut_is_not_served() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "queue"))
    wire.feed(flow(window=0))
    wire.feed(flow(0, 1))
    await asyncio.sleep(0.01)
    wire.feed(flow(0, 0))
    await asyncio.sleep(0.01)
    wire.feed(flow(window=10))
    await asyncio.sleep(0.01)
    wire.feed(close())
    await asyncio.wait_for(task, 5)
    assert wire.named("transfer") == []
    assert error_or_none(wire) is None


async def test_a_receiver_that_takes_settled_gets_settled_transfers() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(
        handshake(), begin(), attach("r", 0, receiver=True, extra={"snd_settle_mode": UByte(1)})
    )
    broker.nodes["queue"].queue.put_nowait(
        Delivery(tag=b"d", payload=encode_message(Message(value="m")))
    )
    wire.feed(credit(0, 1))
    await until(lambda: len(wire.named("transfer")) >= 1)
    assert wire.named("transfer")[0].fields["settled"] is True
    wire.feed(settle(0, ACCEPTED_STATE), close())
    await asyncio.wait_for(task, 5)
    assert error_or_none(wire) is None


async def test_a_disposition_from_the_receiving_side_is_ignored() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "queue"))
    broker.nodes["queue"].queue.put_nowait(
        Delivery(tag=b"d", payload=encode_message(Message(value="m")))
    )
    wire.feed(credit(0, 1))
    await until(lambda: len(wire.named("transfer")) >= 1)
    ignored = Performative(
        "disposition", {"role": False, "first": UInt(0), "settled": True, "state": ACCEPTED_STATE}
    )
    wire.feed(encode_frame(0, ignored))
    await asyncio.sleep(0.01)
    wire.feed(close())
    await asyncio.wait_for(task, 5)
    assert broker.nodes["queue"].settled == []
    assert error_or_none(wire) is None


async def test_a_settlement_with_no_state_closes_a_delivery_with_no_outcome() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "queue"))
    broker.nodes["queue"].queue.put_nowait(
        Delivery(tag=b"d", payload=encode_message(Message(value="m")))
    )
    wire.feed(credit(0, 1))
    await until(lambda: len(wire.named("transfer")) >= 1)
    wire.feed(settle(0, None, settled=True), close())
    await asyncio.wait_for(task, 5)
    assert broker.nodes["queue"].settled == []
    assert error_or_none(wire) is None


async def test_a_released_settlement_is_passed_to_the_node() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "queue"))
    broker.nodes["queue"].queue.put_nowait(
        Delivery(tag=b"d", payload=encode_message(Message(value="m")))
    )
    wire.feed(credit(0, 1))
    await until(lambda: len(wire.named("transfer")) >= 1)
    wire.feed(settle(0, Described(ULong(0x26), [])), close())
    await asyncio.wait_for(task, 5)
    assert broker.nodes["queue"].settled == [(b"d", RELEASED)]


async def test_a_rejection_with_no_error_is_passed_to_the_node_without_one() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "queue"))
    broker.nodes["queue"].queue.put_nowait(
        Delivery(tag=b"d", payload=encode_message(Message(value="m")))
    )
    wire.feed(credit(0, 1))
    await until(lambda: len(wire.named("transfer")) >= 1)
    wire.feed(settle(0, Described(ULong(0x25), [None])), close())
    await asyncio.wait_for(task, 5)
    [(tag, outcome)] = broker.nodes["queue"].settled
    assert tag == b"d"
    assert outcome.state == "rejected"
    assert outcome.condition == ""


async def test_a_settlement_that_fails_at_the_node_is_logged_and_the_connection_goes_on() -> None:
    wire, broker = Wire(), Broker()
    broker.nodes["queue"] = FailingNode("settle", RuntimeError("settle failed"))
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "queue"))
    broker.nodes["queue"].queue.put_nowait(
        Delivery(tag=b"d", payload=encode_message(Message(value="m")))
    )
    wire.feed(credit(0, 1))
    await until(lambda: len(wire.named("transfer")) >= 1)
    wire.feed(settle(0, ACCEPTED_STATE), close())
    await asyncio.wait_for(task, 5)
    assert error_or_none(wire) is None


async def test_a_second_mode_receiver_is_settled_by_us_after_its_own_settlement() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(
        handshake(), begin(), attach("r", 0, receiver=True, extra={"rcv_settle_mode": UByte(1)})
    )
    broker.nodes["queue"].queue.put_nowait(
        Delivery(tag=b"d", payload=encode_message(Message(value="m")))
    )
    wire.feed(credit(0, 1))
    await until(lambda: len(wire.named("transfer")) >= 1)
    wire.feed(settle(0, ACCEPTED_STATE, settled=False), close())
    await asyncio.wait_for(task, 5)
    assert any(
        p.fields["settled"] is True and p.fields["role"] is False for p in wire.named("disposition")
    )


async def test_a_second_mode_settlement_is_acknowledged_with_its_outcome_and_no_error() -> None:
    # The SDK takes an error in the acknowledgement as a failed settlement, so we send none.
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(
        handshake(), begin(), attach("r", 0, receiver=True, extra={"rcv_settle_mode": UByte(1)})
    )
    broker.nodes["queue"].queue.put_nowait(
        Delivery(tag=b"d", payload=encode_message(Message(value="m")))
    )
    wire.feed(credit(0, 1))
    await until(lambda: len(wire.named("transfer")) >= 1)
    dead_letter = Described(ULong(0x1D), ["com.microsoft:dead-letter", "check", None])
    wire.feed(settle(0, Described(ULong(0x25), [dead_letter]), settled=False), close())
    await asyncio.wait_for(task, 5)
    acks = [
        p for p in wire.named("disposition") if p.fields["role"] is False and p.fields["settled"]
    ]
    assert [(p.fields["state"].descriptor, p.fields["state"].value) for p in acks] == [
        (0x25, [None])
    ]


async def test_a_sender_that_asks_for_second_mode_gets_a_settled_disposition() -> None:
    # The official SDK waits for a settled disposition on a send, and Azure settles it at once.
    wire, broker = Wire(), Broker()
    wire.feed(
        handshake(),
        begin(),
        attach("s", 0, receiver=False, extra={"rcv_settle_mode": UByte(1)}),
        transfer_of(0, 0, Described(ULong(0x77), "x")),
        close(),
    )
    await run(wire, broker)
    assert any(
        p.fields["settled"] is True and p.fields["role"] is True for p in wire.named("disposition")
    )


async def test_a_settlement_inside_a_transaction_waits_for_its_discharge() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(handshake(), begin(), coordinator_attach(0), transfer_of(0, 0, DECLARE))
    await until(lambda: any(_declared(p) for p in wire.named("disposition")))
    txn = next(_declared(p) for p in wire.named("disposition") if _declared(p))
    wire.feed(attach_receiver("r", 1, "queue"))
    broker.nodes["queue"].queue.put_nowait(
        Delivery(tag=b"d", payload=encode_message(Message(value="m")))
    )
    wire.feed(credit(1, 1))
    await until(lambda: len(wire.named("transfer")) >= 1)
    held = Described(ULong(TRANSACTIONAL), [txn, ACCEPTED_STATE])
    wire.feed(settle(0, held))
    await asyncio.sleep(0.01)
    assert broker.nodes["queue"].settled == []
    wire.feed(transfer_of(0, 1, Described(ULong(0x32), [txn, False])), close())
    await asyncio.wait_for(task, 5)
    assert broker.nodes["queue"].settled == [(b"d", ACCEPTED)]


async def test_a_settlement_in_an_unknown_transaction_is_held_and_nothing_is_settled() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "queue"))
    broker.nodes["queue"].queue.put_nowait(
        Delivery(tag=b"d", payload=encode_message(Message(value="m")))
    )
    wire.feed(credit(0, 1))
    await until(lambda: len(wire.named("transfer")) >= 1)
    unknown = Described(ULong(TRANSACTIONAL), [b"y" * 16, ACCEPTED_STATE])
    wire.feed(settle(0, unknown), close())
    await asyncio.wait_for(task, 5)
    assert broker.nodes["queue"].settled == []


async def test_a_transactional_state_with_no_outcome_inside_it_is_no_outcome() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "queue"))
    broker.nodes["queue"].queue.put_nowait(
        Delivery(tag=b"d", payload=encode_message(Message(value="m")))
    )
    wire.feed(credit(0, 1))
    await until(lambda: len(wire.named("transfer")) >= 1)
    wire.feed(settle(0, Described(ULong(TRANSACTIONAL), [b"y" * 16, None])), close())
    await asyncio.wait_for(task, 5)
    assert broker.nodes["queue"].settled == []


async def test_a_send_in_an_unknown_transaction_is_rejected() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(
        handshake(),
        begin(),
        attach_sender("s", 0, "queue"),
        transfer_of(
            0,
            0,
            Described(ULong(0x77), "x"),
            state=Described(ULong(TRANSACTIONAL), [b"z" * 16, None]),
        ),
        close(),
    )
    await run(wire, broker)
    assert wire.named("disposition")[-1].fields["state"].descriptor == 0x25


async def test_a_send_in_a_known_transaction_is_held_until_its_discharge() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(handshake(), begin(), coordinator_attach(0), transfer_of(0, 0, DECLARE))
    await until(lambda: any(_declared(p) for p in wire.named("disposition")))
    txn = next(_declared(p) for p in wire.named("disposition") if _declared(p))
    wire.feed(attach_sender("s", 1, "queue"))
    held = transfer_of(
        1, 1, Described(ULong(0x77), "held"), state=Described(ULong(TRANSACTIONAL), [txn, None])
    )
    wire.feed(held)
    await until(lambda: len(wire.named("disposition")) >= 2)
    assert broker.nodes["queue"].sent == []
    wire.feed(transfer_of(0, 2, Described(ULong(0x32), [txn, False])), close())
    await asyncio.wait_for(task, 5)
    assert len(broker.nodes["queue"].sent) == 1


async def test_a_transfer_with_an_empty_transaction_state_is_sent_as_a_plain_send() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(
        handshake(),
        begin(),
        attach_sender("s", 0, "queue"),
        transfer_of(
            0, 0, Described(ULong(0x77), "plain"), state=Described(ULong(TRANSACTIONAL), None)
        ),
        close(),
    )
    await run(wire, broker)
    assert wire.named("disposition")[-1].fields["state"].descriptor == 0x24
    assert len(broker.nodes["queue"].sent) == 1


async def test_an_unsettled_send_inside_a_transaction_gets_a_transactional_state() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(handshake(), begin(), coordinator_attach(0), transfer_of(0, 0, DECLARE))
    await until(lambda: any(_declared(p) for p in wire.named("disposition")))
    txn = next(_declared(p) for p in wire.named("disposition") if _declared(p))
    wire.feed(attach_sender("s", 1, "queue"))
    wire.feed(
        transfer_of(
            1, 1, Described(ULong(0x77), "x"), state=Described(ULong(TRANSACTIONAL), [txn, None])
        )
    )
    await until(lambda: len(wire.named("disposition")) >= 2)
    reply = wire.named("disposition")[-1].fields["state"]
    assert reply.descriptor == TRANSACTIONAL
    assert reply.value[0] == txn
    wire.feed(close())
    await asyncio.wait_for(task, 5)


async def test_a_batch_is_split_into_its_messages_and_sent_as_one_call() -> None:
    wire, broker = Wire(), Broker()
    node = BatchNode()
    broker.nodes["batch"] = node
    inner = [encode_message(Message(value="a")), encode_message(Message(value="b"))]
    batch = encode_message(Message(data=inner))
    wire.feed(
        handshake(),
        begin(),
        attach_sender("s", 0, "batch"),
        _batch_transfer(0, batch),
        close(),
    )
    await run(wire, broker)
    assert node.batches == [inner]
    assert wire.named("disposition")[-1].fields["state"].descriptor == 0x24


def _batch_transfer(handle: int, payload: bytes) -> bytes:
    fields = {
        "handle": UInt(handle),
        "delivery_id": UInt(0),
        "delivery_tag": b"t",
        "message_format": UInt(BATCH_FORMAT),
        "settled": False,
        "more": False,
    }
    return encode_frame(0, Performative("transfer", fields, payload))


async def test_a_batch_that_is_not_a_batch_is_refused_as_a_decode_error() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(
        handshake(),
        begin(),
        attach_sender("s", 0, "queue"),
        _batch_transfer(0, encode_message(Message(data=[]))),
        close(),
    )
    await run(wire, broker)
    assert wire.named("disposition")[-1].fields["state"].descriptor == 0x25


@pytest.mark.parametrize(
    ("outcome", "descriptor"),
    [
        (Outcome("released"), 0x26),
        (Outcome("modified", failed=True, undeliverable=True, changes={"k": 1}), 0x27),
        (Outcome("rejected"), 0x25),
    ],
    ids=["released", "modified", "rejected-without-condition"],
)
async def test_a_send_outcome_is_written_to_the_client_as_its_delivery_state(
    outcome: Outcome, descriptor: int
) -> None:
    wire, broker = Wire(), Broker()
    broker.nodes["queue"] = OutcomeNode(outcome)
    wire.feed(handshake(), begin(), attach_sender("s", 0, "queue"), transfer(0, 0, b"x"), close())
    await run(wire, broker)
    assert wire.named("disposition")[-1].fields["state"].descriptor == descriptor


async def test_a_transfer_past_the_session_window_closes_the_connection() -> None:
    wire, broker = Wire(), Broker()
    flood = b"".join(
        transfer(0, 0, b"x", more=True) for _ in range(connection_module.INCOMING_WINDOW + 1)
    )
    wire.feed(handshake(), begin(), attach_sender("s", 0, "queue"), flood, close())
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == connection_module.LIMIT


async def test_a_first_transfer_with_no_delivery_id_is_invalid() -> None:
    wire, broker = Wire(), Broker()
    fields = {"handle": UInt(0), "delivery_id": None, "delivery_tag": None, "settled": False}
    wire.feed(
        handshake(),
        begin(),
        attach_sender("s", 0, "queue"),
        encode_frame(0, Performative("transfer", fields, b"x")),
    )
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == INVALID


async def test_a_transfer_on_a_link_that_does_not_send_is_illegal() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "queue"), transfer(0, 0, b"x"))
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == ILLEGAL


async def test_a_transfer_on_no_link_is_illegal() -> None:
    wire, broker = Wire(), Broker()
    wire.feed(handshake(), begin(), transfer(3, 0, b"x"))
    await run(wire, broker)
    assert error_of(wire.named("close")[0]) == ILLEGAL


async def test_an_attach_reply_names_the_session_the_node_accepted() -> None:
    wire, broker = Wire(), Broker()
    broker.nodes["sessions"] = SessionNode()
    wire.feed(handshake(), begin(), attach_receiver("r", 0, "sessions"), close())
    await run(wire, broker)
    reply = wire.named("attach")[-1]
    assert reply.fields["properties"] == {Symbol("com.microsoft:locked-until-utc"): 1234}
    source = reply.fields["source"]
    assert source.value[7][Symbol("com.microsoft:session-filter")] == "session-7"


async def test_an_accepted_session_keeps_the_filters_the_source_already_had() -> None:
    wire, broker = Wire(), Broker()
    broker.nodes["sessions"] = SessionNode()
    source = Described(
        ULong(0x28), ["sessions", None, None, None, None, None, None, {Symbol("keep"): "yes"}]
    )
    wire.feed(
        handshake(),
        begin(),
        attach("r", 0, receiver=True, address="sessions", extra={"source": source}),
        close(),
    )
    await run(wire, broker)
    filters = wire.named("attach")[-1].fields["source"].value[7]
    assert filters[Symbol("keep")] == "yes"
    assert filters[Symbol("com.microsoft:session-filter")] == "session-7"


async def test_an_accepted_session_on_a_sending_link_with_no_source_gets_a_source_of_its_own() -> (
    None
):
    wire, broker = Wire(), Broker()
    broker.nodes["sessions"] = SessionNode()
    sender = attach("s", 0, receiver=False, address="sessions", extra={"source": None})
    wire.feed(handshake(), begin(), sender, close())
    await run(wire, broker)
    source = wire.named("attach")[-1].fields["source"]
    assert source.value[7][Symbol("com.microsoft:session-filter")] == "session-7"


async def test_a_gated_send_whose_link_closes_in_the_meantime_is_answered_without_a_grant() -> None:
    wire, broker = Wire(), Broker()
    node = GatedNode()
    broker.nodes["gated"] = node
    task = start(wire, broker)
    wire.feed(handshake(), begin(), attach_sender("s", 0, "gated"), transfer(0, 0, b"x"))
    await asyncio.wait_for(node.entered.wait(), 5)
    await broker.links[0].detach()
    node.release.set()
    wire.feed(close())
    await asyncio.wait_for(task, 5)
    assert error_or_none(wire) is None
    assert len(wire.named("disposition")) == 1


async def test_a_write_that_fails_while_closing_is_swallowed() -> None:
    wire = BreakingWire(writes=5)
    broker = Broker()
    wire.feed(handshake(), credit(0, 1))
    await run(wire, broker)
    assert wire.closed


def _declared(p: Performative) -> bytes | None:
    state = p.fields["state"]
    if state is None or state.descriptor != 0x33:
        return None
    return bytes(state.value[0])


class GatedSettleNode(Node):
    """A node whose settle waits for the test to let it finish."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def settle(self, delivery: Delivery, outcome: Outcome) -> None:
        self.entered.set()
        await self.release.wait()
        await super().settle(delivery, outcome)


async def test_a_link_closed_from_the_broker_side_takes_only_its_own_unsettled_deliveries() -> None:
    wire, broker = Wire(), Broker()
    broker.nodes["other"] = Node()
    task = start(wire, broker)
    wire.feed(
        handshake(), begin(), attach_receiver("r", 0, "queue"), attach_receiver("s", 1, "other")
    )
    broker.nodes["queue"].queue.put_nowait(
        Delivery(tag=b"d", payload=encode_message(Message(value="m")))
    )
    broker.nodes["other"].queue.put_nowait(
        Delivery(tag=b"o", payload=encode_message(Message(value="m")))
    )
    wire.feed(credit(0, 1))
    await until(lambda: len(wire.named("transfer")) >= 1)
    wire.feed(credit(1, 1))
    await until(lambda: len(wire.named("transfer")) >= 2)
    await broker.links[0].detach()
    wire.feed(settle(0, ACCEPTED_STATE), settle(1, ACCEPTED_STATE))
    await asyncio.sleep(0.01)
    wire.feed(close())
    await asyncio.wait_for(task, 5)
    assert broker.nodes["queue"].settled == []
    assert broker.nodes["other"].settled == [(b"o", ACCEPTED)]


async def test_a_settlement_for_a_delivery_whose_link_closed_during_it_is_skipped() -> None:
    wire, broker = Wire(), Broker()
    gated = GatedSettleNode()
    broker.nodes["gated"] = gated
    task = start(wire, broker)
    wire.feed(
        handshake(), begin(), attach_receiver("a", 0, "gated"), attach_receiver("b", 1, "queue")
    )
    gated.queue.put_nowait(Delivery(tag=b"a", payload=encode_message(Message(value="m"))))
    broker.nodes["queue"].queue.put_nowait(
        Delivery(tag=b"b", payload=encode_message(Message(value="m")))
    )
    wire.feed(credit(0, 1))
    await until(lambda: len(wire.named("transfer")) >= 1)
    wire.feed(credit(1, 1))
    await until(lambda: len(wire.named("transfer")) >= 2)
    both = {
        "role": True,
        "first": UInt(0),
        "last": UInt(1),
        "settled": True,
        "state": ACCEPTED_STATE,
    }
    wire.feed(encode_frame(0, Performative("disposition", both)))
    await asyncio.wait_for(gated.entered.wait(), 5)
    await broker.links[1].detach()
    gated.release.set()
    wire.feed(close())
    await asyncio.wait_for(task, 5)
    assert gated.settled == [(b"a", ACCEPTED)]
    assert broker.nodes["queue"].settled == []


async def test_a_send_in_a_transaction_that_another_entity_has_taken_is_refused() -> None:
    wire, broker = Wire(), Broker()
    task = start(wire, broker)
    wire.feed(handshake(), begin(), coordinator_attach(0), transfer_of(0, 0, DECLARE))
    await until(lambda: any(_declared(p) for p in wire.named("disposition")))
    txn = next(_declared(p) for p in wire.named("disposition") if _declared(p))
    broker.nodes["second"] = Node()
    wire.feed(attach_sender("first", 1, "queue"), attach_sender("second", 2, "second"))
    wire.feed(
        transfer_of(
            1, 1, Described(ULong(0x77), "one"), state=Described(ULong(TRANSACTIONAL), [txn, None])
        )
    )
    await until(lambda: len(wire.named("disposition")) >= 2)
    wire.feed(
        transfer_of(
            2, 2, Described(ULong(0x77), "two"), state=Described(ULong(TRANSACTIONAL), [txn, None])
        )
    )
    await until(lambda: len(wire.named("disposition")) >= 3)
    refused = wire.named("disposition")[-1].fields["state"]
    assert refused.descriptor == 0x25
    assert error_of_state(refused) == NOT_ALLOWED_CONDITION
    wire.feed(close())
    await asyncio.wait_for(task, 5)


def error_of_state(state: Described) -> str:
    return str(state.value[0].value[0])
