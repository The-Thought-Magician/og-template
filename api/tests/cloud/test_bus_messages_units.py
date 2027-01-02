"""The parts of the bus's messages that need no database: raw sections, batches and transactions.

The byte examples are made by the codec itself, and the checks are on what must stay the same:
the body and the properties of a message, byte for byte, after the broker changes its header."""

import pytest

from app.cloud.bus import ACCEPTED, DEAD_LETTER_CONDITION, DEFER, Outcome
from app.cloud.bus.batch import split_batch
from app.cloud.bus.codec import (
    CodecError,
    Described,
    Message,
    UInt,
    ULong,
    decode_message,
    encode_message,
    restamp,
    split_sections,
)
from app.cloud.bus.transactions import (
    DECLARE,
    DISCHARGE,
    UNKNOWN_TXN,
    Coordinator,
    Transactions,
    add_send,
    add_settle,
)


def sample() -> bytes:
    return encode_message(
        Message(properties={"message-id": "m1"}, application={"k": "v"}, value="body")
    )


def test_restamp_keeps_the_body_and_the_properties_as_sent() -> None:
    raw = sample()
    before = dict(split_sections(raw))
    out = restamp(raw, annotations={"x-opt-sequence-number": ULong(7)})
    after = dict(split_sections(out))
    assert after[0x77] == before[0x77]
    assert after[0x73] == before[0x73]
    assert decode_message(out).annotations["x-opt-sequence-number"] == 7


def test_restamp_adds_a_header_the_message_did_not_have() -> None:
    out = restamp(encode_message(Message(value="x")), header={"delivery-count": UInt(2)})
    assert decode_message(out).header["delivery-count"] == 2
    assert [code for code, _ in split_sections(out)][0] == 0x70


def test_restamp_applies_application_properties_on_top_of_the_sent_ones() -> None:
    out = restamp(sample(), application={"k": "new", "extra": 1})
    application = decode_message(out).application
    assert application == {"k": "new", "extra": 1}


def test_a_section_without_a_descriptor_is_refused() -> None:
    with pytest.raises(CodecError):
        split_sections(b"\x40")


def test_a_batch_of_nothing_is_refused() -> None:
    with pytest.raises(CodecError):
        split_batch(encode_message(Message(value="no data")))


def test_a_batch_with_an_empty_message_is_refused() -> None:
    with pytest.raises(CodecError):
        split_batch(encode_message(Message(data=[b""])))


def test_the_dead_letter_condition_is_the_client_one() -> None:
    assert DEAD_LETTER_CONDITION == "com.microsoft:dead-letter"
    assert DEFER.undeliverable and DEFER.failed
    assert ACCEPTED.state == "accepted"


def test_a_transaction_commits_its_sends_and_settlements() -> None:
    import asyncio

    async def scenario() -> list[str]:
        transactions = Transactions()
        txn_id = transactions.declare()
        txn = transactions.get(txn_id)
        assert txn is not None and transactions.bind(txn, "queue-a")
        done: list[str] = []

        async def commit_send() -> None:
            done.append("send")

        async def commit_settle() -> None:
            done.append("settle")

        async def roll_back() -> None:
            done.append("released")

        add_send(txn, commit_send)
        add_settle(txn, commit_settle, roll_back)
        assert await transactions.discharge(txn_id, fail=False) == ""
        assert await transactions.discharge(txn_id, fail=False) == UNKNOWN_TXN
        return done

    assert asyncio.run(scenario()) == ["send", "settle"]


def test_a_rollback_gives_back_the_settlements_and_drops_the_sends() -> None:
    import asyncio

    async def scenario() -> list[str]:
        transactions = Transactions()
        txn_id = transactions.declare()
        txn = transactions.get(txn_id)
        assert txn is not None
        done: list[str] = []

        async def commit_send() -> None:
            done.append("send")

        async def roll_back() -> None:
            done.append("released")

        add_send(txn, commit_send)
        add_settle(txn, lambda: asyncio.sleep(0), roll_back)
        await transactions.roll_back_all()
        return done

    assert asyncio.run(scenario()) == ["released"]


def test_a_transaction_works_on_one_entity_only() -> None:
    transactions = Transactions()
    txn = transactions.get(transactions.declare())
    assert txn is not None
    assert transactions.bind(txn, "queue-a")
    assert not transactions.bind(txn, "queue-b")


def test_the_coordinator_declares_and_discharges_by_message() -> None:
    import asyncio

    async def scenario() -> tuple[Outcome, Outcome, Outcome]:
        transactions = Transactions()
        coordinator = Coordinator(transactions)
        declare = encode_message(Message(value=Described(ULong(DECLARE), [])))
        declared = await coordinator.send(declare, settled=False)
        assert declared.state == "declared" and declared.txn
        discharge = encode_message(
            Message(value=Described(ULong(DISCHARGE), [declared.txn, False]))
        )
        committed = await coordinator.send(discharge, settled=False)
        again = await coordinator.send(discharge, settled=False)
        return declared, committed, again

    declared, committed, again = asyncio.run(scenario())
    assert committed.state == "accepted"
    assert again.state == "rejected"
    assert again.condition == "amqp:transaction:unknown-id"


def test_a_failed_commit_step_is_rejected_as_a_rollback_and_stops_the_rest() -> None:
    import asyncio

    async def scenario() -> tuple[list[str], Outcome]:
        transactions = Transactions()
        coordinator = Coordinator(transactions)
        txn = transactions.get(transactions.declare())
        assert txn is not None
        done: list[str] = []

        async def fails() -> None:
            raise RuntimeError("the queue is gone")

        async def after() -> None:
            done.append("after")

        async def roll_back() -> None:
            done.append("released")

        add_settle(txn, fails, roll_back)
        add_settle(txn, after, roll_back)
        discharge = encode_message(Message(value=Described(ULong(DISCHARGE), [txn.txn_id, False])))
        outcome = await coordinator.send(discharge, settled=False)
        return done, outcome

    done, outcome = asyncio.run(scenario())
    assert done == []
    assert outcome.state == "rejected"
    assert outcome.condition == "amqp:transaction:rollback"


def test_a_failed_rollback_step_is_logged_and_the_others_still_run() -> None:
    import asyncio

    async def scenario() -> list[str]:
        transactions = Transactions()
        txn = transactions.get(transactions.declare())
        assert txn is not None
        done: list[str] = []

        async def broken() -> None:
            raise RuntimeError("gone")

        async def released() -> None:
            done.append("released")

        add_settle(txn, broken, broken)
        add_settle(txn, released, released)
        assert await transactions.discharge(txn.txn_id, fail=True) == ""
        return done

    assert asyncio.run(scenario()) == ["released"]


def test_a_coordinator_message_that_is_not_a_transaction_call_is_refused() -> None:
    import asyncio

    async def scenario() -> Outcome:
        coordinator = Coordinator(Transactions())
        return await coordinator.send(encode_message(Message(value="hello")), settled=False)

    outcome = asyncio.run(scenario())
    assert outcome.state == "rejected"
    assert outcome.condition == "amqp:not-implemented"
