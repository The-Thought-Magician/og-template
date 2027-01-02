"""Transactions: what a client does inside one declared transaction waits for the discharge.

The client declares a transaction on the `$coordinator` link and gets a new id. Sends and
settlements that carry the id are held by the connection until a discharge. A commit runs what
was held, and a rollback gives back the settlements, so their messages are ready again. A
transaction works on one entity only, as in Azure. The ids and the wait are per connection.

The message bodies are from the AMQP transactions specification, which was not read for this
part. The codes 0x31 to 0x34 are not confirmed against the text of that specification.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from app.cloud.bus import ACCEPTED, Outcome
from app.cloud.bus.codec import Described, Message, ULong, decode_message

log = logging.getLogger("app.cloud.bus")

DECLARE = 0x31
DISCHARGE = 0x32
DECLARED = 0x33
TRANSACTIONAL = 0x34
UNKNOWN_TXN = "amqp:transaction:unknown-id"
ROLLED_BACK = "amqp:transaction:rollback"
NOT_ALLOWED = "amqp:not-allowed"
ONE_ENTITY = "A transaction works on one entity only."

Action = Callable[[], Awaitable[Any]]


@dataclass(eq=False)
class Transaction:
    """The work of one transaction. commits run on a commit, rollbacks on a rollback."""

    txn_id: bytes
    address: str = ""
    commits: list[Action] = field(default_factory=list)
    rollbacks: list[Action] = field(default_factory=list)


class Transactions:
    """The open transactions of one connection."""

    def __init__(self) -> None:
        self._open: dict[bytes, Transaction] = {}

    def declare(self) -> bytes:
        txn_id = uuid4().bytes
        self._open[txn_id] = Transaction(txn_id)
        return txn_id

    def get(self, txn_id: bytes) -> Transaction | None:
        return self._open.get(txn_id)

    def bind(self, txn: Transaction, address: str) -> bool:
        """Ties the transaction to the first entity it touches. False for any other entity."""
        if not txn.address:
            txn.address = address
        return txn.address == address

    async def discharge(self, txn_id: bytes, fail: bool) -> str:
        """Ends the transaction: commits it, or rolls it back when `fail` is set. Returns "" when
        it is done, UNKNOWN_TXN when the id is not open, and ROLLED_BACK when a commit step
        failed. The steps after the failed one are not run, so their messages stay locked until
        the lock runs out, and are then sent again (at least once)."""
        txn = self._open.pop(txn_id, None)
        if txn is None:
            return UNKNOWN_TXN
        if fail:
            for action in txn.rollbacks:
                await _run_quietly(action)
            return ""
        for action in txn.commits:
            try:
                await action()
            except Exception as error:
                log.error("transaction step failed: %s", type(error).__name__)
                return ROLLED_BACK
        return ""

    async def roll_back_all(self) -> None:
        for txn_id in list(self._open):
            await self.discharge(txn_id, fail=True)


async def _run_quietly(action: Action) -> None:
    try:
        await action()
    except Exception as error:
        log.error("transaction step failed: %s", type(error).__name__)


def add_settle(txn: Transaction, commit: Action, rollback: Action) -> None:
    txn.commits.append(commit)
    txn.rollbacks.append(rollback)


def add_send(txn: Transaction, commit: Action) -> None:
    # A send that is rolled back is dropped, so it has no rollback step.
    txn.commits.append(commit)


class Coordinator:
    """The `$coordinator` link: declares a transaction, and discharges one. Its only node."""

    requests = False

    def __init__(self, transactions: Transactions) -> None:
        self._transactions = transactions

    async def send(self, message: bytes, settled: bool) -> Outcome:
        body = _body(decode_message(message))
        if not isinstance(body, Described) or not isinstance(body.descriptor, int):
            return Outcome("rejected", "amqp:not-implemented", "The coordinator call is not known.")
        code = int(body.descriptor)
        if code == DECLARE:
            return Outcome("declared", txn=self._transactions.declare())
        if code == DISCHARGE:
            return await self._discharge(body.value)
        return Outcome("rejected", "amqp:not-implemented", "The coordinator call is not known.")

    async def _discharge(self, value: Any) -> Outcome:
        items = list(value) if isinstance(value, list) else []
        if not items or not isinstance(items[0], bytes | bytearray):
            return Outcome("rejected", UNKNOWN_TXN, "The transaction id is not right.")
        fail = bool(items[1]) if len(items) > 1 else False
        status = await self._transactions.discharge(bytes(items[0]), fail)
        if status == UNKNOWN_TXN:
            return Outcome("rejected", UNKNOWN_TXN, "The transaction is not known.")
        if status:
            text = "A step of the transaction failed, so it was undone."
            return Outcome("rejected", status, text)
        return ACCEPTED

    async def close(self) -> None:
        return None


def _body(message: Message) -> Any:
    return message.value


def declared_state(txn_id: bytes) -> Described:
    return Described(ULong(DECLARED), [txn_id])


def transactional_state(txn_id: bytes, inner: Described | None) -> Described:
    return Described(ULong(TRANSACTIONAL), [txn_id, inner])


__all__ = [
    "Coordinator",
    "Transaction",
    "Transactions",
    "add_send",
    "add_settle",
    "declared_state",
    "transactional_state",
]
