"""Firestore transactions: begin, rollback, the reads a transaction made, and the checks at commit.

Each call is one Postgres transaction. A write or a commit takes a lock per document name, in
name order, so parallel writers wait for each other. A read-write transaction remembers the update
time of each document it read; its commit fails (ABORTED, as Firestore does) when one has changed.
Phantoms are not guarded: a query's results that appear later are not seen by the commit check.
"""

import secrets
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.data.google_values import b64, b64_text
from app.cloud.data.tables_google import (
    FirestoreDocument,
    FirestoreTransaction,
    FirestoreTransactionRead,
)

# Firestore's limits on a transaction: 270 seconds in all, 60 seconds idle (facts file, S6).
MAX_AGE = timedelta(seconds=270)
MAX_IDLE = timedelta(seconds=60)
LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))")


def aborted() -> Refused:
    return Refused(
        "ABORTED",
        "Another write changed a document this transaction read. Run the transaction again.",
        409,
    )


async def lock_names(session: AsyncSession, database: str, names: Iterable[str]) -> None:
    """Locks each document name until the call ends. Sorted, so two calls never wait in a loop."""
    for key in sorted({f"firestore:{database}:{name}" for name in names}):
        await session.execute(LOCK, {"key": key})


async def begin(call: Call, database: str, read_only: bool) -> dict[str, Any]:
    txn_id = secrets.token_bytes(16)
    call.session.add(
        FirestoreTransaction(
            id=txn_id,
            database=database,
            read_only=read_only,
            started=call.now,
            last_used=call.now,
        )
    )
    await call.session.flush()
    return {"transaction": b64_text(txn_id)}


async def use(call: Call, database: str, token: Any) -> FirestoreTransaction:
    """The open transaction of a token, with its last use set to now. Refuses one that is gone
    or too old. Not called for a call with no transaction."""
    txn_id = b64(token)
    txn = await call.session.get(FirestoreTransaction, txn_id)
    if txn is None or txn.database != database:
        raise Refused("INVALID_ARGUMENT", "This transaction is not open on this database.", 400)
    if call.now - txn.started > MAX_AGE or call.now - txn.last_used > MAX_IDLE:
        await finish(call.session, txn)
        raise Refused("ABORTED", "The transaction expired. Run it again.", 409)
    txn.last_used = call.now
    return txn


async def remember(
    session: AsyncSession,
    txn: FirestoreTransaction | None,
    docs: Iterable[tuple[str, datetime | None]],
) -> None:
    """Keeps the update time of each document a read-write transaction read."""
    if txn is None or txn.read_only:
        return
    for name, update_time in docs:
        await session.merge(
            FirestoreTransactionRead(transaction_id=txn.id, name=name, update_time=update_time)
        )


async def check_reads(session: AsyncSession, txn: FirestoreTransaction) -> None:
    """At commit: locks what was read, then refuses when any of it has changed since."""
    reads = (
        (
            await session.execute(
                select(FirestoreTransactionRead).where(
                    FirestoreTransactionRead.transaction_id == txn.id
                )
            )
        )
        .scalars()
        .all()
    )
    await lock_names(session, txn.database, [read.name for read in reads])
    for read in reads:
        current = await session.scalar(
            select(FirestoreDocument.update_time).where(
                FirestoreDocument.database == txn.database,
                FirestoreDocument.name == read.name,
            )
        )
        if current != read.update_time:
            raise aborted()


async def finish(session: AsyncSession, txn: FirestoreTransaction) -> None:
    """Ends a transaction at its commit or its rollback, and drops the reads it remembered."""
    await session.execute(
        delete(FirestoreTransactionRead).where(FirestoreTransactionRead.transaction_id == txn.id)
    )
    await session.delete(txn)
    await session.flush()
