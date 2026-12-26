"""The owner's refund command: uv run python -m app.refund <payment id> [amount]

The amount is in the smallest unit of the currency. Without it, all that is left is refunded.
"""

import asyncio
import sys
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.config import Settings
from app.models import Payment
from app.platforms import payments as platforms
from app.platforms.payments import OneTimePayments, PaymentFailed, Refunds


class Refused(Exception):
    pass


async def refund(
    session: AsyncSession, http: httpx.AsyncClient, payment_id: UUID, amount: int | None
) -> str:
    matches = Payment.id == payment_id
    if await session.scalar(select(Payment.id).where(matches)) is None:
        raise Refused("There is no payment with that id.")
    # Held until the commit. A second run is turned away, not made to wait and refund again.
    row = await session.scalar(select(Payment).where(matches).with_for_update(skip_locked=True))
    if row is None:
        raise Refused("This payment is being changed right now. Try again.")
    provider = platforms.available(row.provider, http)
    if not isinstance(provider, OneTimePayments) or not isinstance(provider, Refunds):
        raise Refused(f"Refunds through {row.provider} are not set up.")
    row.status = (await provider.read_payment(row.external_id)).status
    if row.status != "paid":
        raise Refused("This payment is not paid.")
    left = row.amount - row.refunded_amount
    wanted = left if amount is None else amount
    if not 0 < wanted <= left:
        raise Refused(f"Only {left} {row.currency} is left to refund, in its smallest unit.")
    # The key names what was refunded before, so a rerun after a lost answer refunds once.
    await provider.refund(row.external_id, wanted, f"refund-{row.id}-{row.refunded_amount}")
    row.refunded_amount += wanted
    await session.commit()
    return f"Refunded {wanted} {row.currency}, in its smallest unit."


async def run(args: list[str]) -> int:
    try:
        payment_id = UUID(args[0])
        amount = int(args[1]) if len(args) > 1 else None
    except (IndexError, ValueError):
        print("Usage: python -m app.refund <payment id> [amount]", file=sys.stderr)
        return 2
    engine = create_async_engine(Settings().database_url)  # pyright: ignore[reportCallIssue]
    try:
        async with (
            AsyncSession(engine, expire_on_commit=False) as session,
            httpx.AsyncClient(timeout=30) as http,
        ):
            print(await refund(session, http, payment_id, amount))
    except Refused as error:
        print(error, file=sys.stderr)
        return 1
    except PaymentFailed as error:
        print(
            f"{error.platform} failed: http_status={error.http_status} code={error.code}",
            file=sys.stderr,
        )
        return 1
    finally:
        await engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run(sys.argv[1:])))
