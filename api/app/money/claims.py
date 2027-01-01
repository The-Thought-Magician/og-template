"""Claims: "Pay me back" on an entry, and what an owner does with it.

The person who paid asks to be paid back. An owner approves the claim, refuses it with a reason,
and then marks an approved one paid. Another owner must approve a claim of your own, unless you
are the only owner. Money a claim is about still counts as spending.
"""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.inputs import Comment
from app.models import MoneyEntry, TeamMember
from app.money.categories import check_open
from app.money.entries import EntryOut, out
from app.money.shares import has_shares, shares_of

router = APIRouter(prefix="/api")

NOT_SPENDING = "Only a spending can be paid back."
NOT_PAYER = "Only the person who paid can ask to be paid back."
NOT_CLAIMABLE = "This is already waiting, approved or paid."
SPLIT_CLAIM = "A split entry is already shared, so it cannot be claimed."
OWN_CLAIM = "Another owner must approve a claim of your own."
NO_REASON = "Give a reason for refusing."
NOT_WAITING = "Only a waiting claim can be approved or refused."
NOT_APPROVED = "Only an approved claim can be marked paid."
CLAIMABLE = ("ok", "refused")


class Decision(BaseModel):
    decision: Literal["approve", "refuse", "paid"]
    reason: Comment | None = None


async def owners_of(session: AsyncSession, team_id: UUID) -> int:
    return (
        await session.scalar(
            select(func.count()).where(TeamMember.team_id == team_id, TeamMember.role == "owner")
        )
        or 0
    )


async def shown(session: AsyncSession, entry: MoneyEntry) -> EntryOut:
    split = await shares_of(session, [entry.id])
    return out(entry, split.get(entry.id, []))


@router.post("/entries/{entry_id}/claim")
async def claim(entry_id: UUID, user: CurrentUser, session: Session) -> EntryOut:
    entry, ledger, _ = await find(session, MoneyEntry, entry_id, user.id, "member", lock=True)
    check_open(ledger)
    if entry.kind != "spending":
        raise HTTPException(422, NOT_SPENDING)
    payer = entry.paid_by if entry.paid_by is not None else entry.made_by
    if payer != user.id:
        raise HTTPException(403, NOT_PAYER)
    if entry.state not in CLAIMABLE:
        raise HTTPException(409, NOT_CLAIMABLE)
    if await has_shares(session, entry.id):
        raise HTTPException(409, SPLIT_CLAIM)
    entry.state = "waiting"
    entry.claimed_by = user.id
    entry.claim_reason = None
    await session.commit()
    return await shown(session, entry)


@router.post("/entries/{entry_id}/decide")
async def decide(entry_id: UUID, body: Decision, user: CurrentUser, session: Session) -> EntryOut:
    """Approve, refuse or mark paid. Owners only."""
    entry, ledger, _ = await find(session, MoneyEntry, entry_id, user.id, "owner", lock=True)
    check_open(ledger)
    if body.decision == "paid":
        if entry.state != "approved":
            raise HTTPException(409, NOT_APPROVED)
        entry.state = "paid"
    else:
        if entry.state != "waiting":
            raise HTTPException(409, NOT_WAITING)
        if body.decision == "approve":
            if entry.claimed_by == user.id and await owners_of(session, ledger.team_id) > 1:
                raise HTTPException(403, OWN_CLAIM)
            entry.state = "approved"
            entry.claim_reason = None
        else:
            if body.reason is None:
                raise HTTPException(422, NO_REASON)
            entry.state = "refused"
            entry.claim_reason = body.reason
    await session.commit()
    return await shown(session, entry)
