"""The coordinator's calls that the transaction tests do not reach: a call that is neither a declare
nor a discharge is refused as not implemented, and a discharge with no transaction id is refused as
an unknown transaction."""

from __future__ import annotations

from app.cloud.bus import Outcome
from app.cloud.bus.codec import Described, Message, ULong, encode_message
from app.cloud.bus.transactions import DECLARE, DISCHARGE, UNKNOWN_TXN, Coordinator, Transactions

OTHER_CALL = 0x99


async def call(coordinator: Coordinator, descriptor: int, value: object) -> Outcome:
    return await coordinator.send(
        encode_message(Message(value=Described(ULong(descriptor), value))), settled=False
    )


async def test_a_coordinator_call_that_is_not_declare_or_discharge_is_not_implemented() -> None:
    outcome = await call(Coordinator(Transactions()), OTHER_CALL, [])
    assert outcome.state == "rejected"
    assert outcome.condition == "amqp:not-implemented"


async def test_a_discharge_with_no_transaction_id_is_refused_as_an_unknown_transaction() -> None:
    coordinator = Coordinator(Transactions())
    outcome = await call(coordinator, DISCHARGE, [])
    assert outcome.state == "rejected"
    assert outcome.condition == UNKNOWN_TXN
    declared = await call(coordinator, DECLARE, [])
    assert declared.state == "declared" and declared.txn
    not_an_id = await call(coordinator, DISCHARGE, ["not bytes", False])
    assert not_an_id.state == "rejected"
    assert not_an_id.condition == UNKNOWN_TXN
