"""The wire parts of the messages: the coordinator, a drain, settle modes and the outcomes the
client sends. They use the fake broker and the frame helpers of the connection tests."""

from typing import Any

from app.cloud.bus import ACCEPTED, Delivery, Outcome
from app.cloud.bus.codec import Described, Message, Symbol, UInt, ULong, encode_message
from app.cloud.bus.connection import _outcome
from app.cloud.bus.frames import Performative, encode_frame
from tests.cloud.test_bus_connection import (
    Broker,
    Node,
    Wire,
    begin,
    close,
    opening,
    run,
    sign_in,
    start,
    until,
)


class DrainNode(Node):
    """A node with ready messages: a drain takes what is ready, and nothing waits."""

    def __init__(self, ready: int) -> None:
        super().__init__()
        self.ready = ready

    async def poll(self, credit: int) -> list[Delivery]:
        found = [
            Delivery(tag=str(n).encode(), payload=encode_message(Message(value="m")))
            for n in range(min(credit, self.ready))
        ]
        self.ready -= len(found)
        return found


def coordinator_attach(handle: int) -> bytes:
    fields: dict[str, Any] = {
        "name": "coordinator",
        "handle": UInt(handle),
        "role": False,
        "target": Described(ULong(0x30), [None]),
        "source": Described(ULong(0x28), [None]),
    }
    return encode_frame(0, Performative("attach", fields))


def transfer_of(
    handle: int, number: int, body: Described, *, state: Described | None = None
) -> bytes:
    fields: dict[str, Any] = {
        "handle": UInt(handle),
        "delivery_id": UInt(number),
        "delivery_tag": b"t",
        "settled": False,
        "more": False,
        "state": state,
    }
    return encode_frame(0, Performative("transfer", fields, encode_message(Message(value=body))))


async def test_a_declare_on_the_coordinator_gets_a_transaction_id() -> None:
    wire, broker = Wire(), Broker()
    declare = Described(ULong(0x31), [])
    wire.feed(
        sign_in(), opening(), begin(), coordinator_attach(0), transfer_of(0, 0, declare), close()
    )
    await run(wire, broker)
    (declared,) = [p for p in wire.named("disposition") if p.fields["state"] is not None]
    assert declared.fields["state"].descriptor == 0x33
    assert len(declared.fields["state"].value[0]) == 16
    # The coordinator is not a broker link: the broker never saw it.
    assert all(link.address != "$coordinator" for link in broker.links)


async def test_a_drain_sends_what_is_ready_and_gives_back_the_rest() -> None:
    wire, broker = Wire(), Broker()
    broker.nodes["queue"] = DrainNode(ready=2)
    attach = encode_frame(
        0,
        Performative(
            "attach",
            {
                "name": "receiver",
                "handle": UInt(0),
                "role": True,
                "source": Described(ULong(0x28), ["queue"]),
                "target": Described(ULong(0x29), [None]),
            },
        ),
    )
    flow = encode_frame(
        0,
        Performative(
            "flow",
            {
                "next_incoming_id": UInt(0),
                "incoming_window": UInt(100),
                "next_outgoing_id": UInt(0),
                "outgoing_window": UInt(100),
                "handle": UInt(0),
                "delivery_count": UInt(0),
                "link_credit": UInt(5),
                "drain": True,
            },
        ),
    )
    wire.feed(sign_in(), opening(), begin(), attach, flow)
    task = start(wire, broker)
    await until(lambda: len(wire.named("flow")) >= 1)
    wire.feed(close())
    await task
    (last,) = wire.named("flow")[-1:]
    assert last.fields["link_credit"] == 0
    assert last.fields["delivery_count"] == 5
    assert len(wire.named("transfer")) == 2


async def test_a_client_that_takes_settled_gets_a_settled_link() -> None:
    wire, broker = Wire(), Broker()
    broker.nodes["queue"] = Node()
    attach = encode_frame(
        0,
        Performative(
            "attach",
            {
                "name": "settled",
                "handle": UInt(0),
                "role": True,
                "snd_settle_mode": UInt(1),
                "source": Described(ULong(0x28), ["queue"]),
                "target": Described(ULong(0x29), [None]),
            },
        ),
    )
    wire.feed(sign_in(), opening(), begin(), attach, close())
    await run(wire, broker)
    assert broker.links[-1].snd_settle_mode == 1


def test_a_rejected_outcome_keeps_its_info_map() -> None:
    error = Described(
        ULong(0x1D), [Symbol("com.microsoft:dead-letter"), "d", {Symbol("DeadLetterReason"): "r"}]
    )
    outcome = _outcome(Described(ULong(0x25), [error]))
    assert outcome == Outcome(
        "rejected", "com.microsoft:dead-letter", "d", info={"DeadLetterReason": "r"}
    )


def test_an_abandon_and_a_defer_read_their_flags() -> None:
    abandon = _outcome(Described(ULong(0x27), [True, False]))
    defer = _outcome(Described(ULong(0x27), [True, True, {Symbol("k"): "v"}]))
    assert abandon is not None and abandon.state == "modified" and not abandon.undeliverable
    assert defer is not None and defer.undeliverable and defer.changes == {"k": "v"}
    assert _outcome(Described(ULong(0x24), [])) == ACCEPTED
