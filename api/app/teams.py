"""Teams, the people in them and the invites to join.

Every change to a team locks its row first and only then reads roles and counts, so two
parallel requests see each other's work.
"""

import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import ColumnElement, SQLColumnExpression, delete, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounts import deliver
from app.auth import CurrentUser, Email, Name, digest, lock_user, readable
from app.config import AppSettings, Settings
from app.db import Session
from app.live_changes import BookTeller, Teller
from app.models import (
    Board,
    BoardRule,
    Card,
    CardPerson,
    InviteEmail,
    Team,
    TeamInvite,
    TeamMember,
    User,
)
from app.platforms.email import Email as Mail
from app.platforms.email import Sender
from app.platforms.email.outbox import Outbox
from app.tables.people import drop_person

router = APIRouter(prefix="/api/teams")

Role = Literal["owner", "member", "viewer"]
ROLES: tuple[Role, ...] = ("owner", "member", "viewer")
RANK: dict[str, int] = {"viewer": 0, "member": 1, "owner": 2}
INVITE_LIFETIME = timedelta(days=7)

NOT_FOUND = "That team does not exist."
NOT_ALLOWED = "Your role in this team does not allow that."
NO_PERSON = "That person is not in the team."
NO_INVITE = "That invite does not exist."
INVITE_USED = "That invite has been used or has expired."
OTHER_ADDRESS = "Sign in with the email address that was invited."
ALREADY_IN = "That person is already in the team."
LAST_OWNER = "A team needs an owner. Make someone else an owner first."


class TeamName(BaseModel):
    name: Annotated[Name, AfterValidator(readable)]


class NewInvite(BaseModel):
    email: Email
    role: Role


class Code(BaseModel):
    token: str = Field(max_length=200)


class NewRole(BaseModel):
    role: Role


class TeamSummary(BaseModel):
    id: UUID
    name: str
    role: str
    pro: bool


class Limits(BaseModel):
    people: int
    boards: int


class Person(BaseModel):
    user_id: UUID
    name: str | None
    email: str
    role: str


class Invite(BaseModel):
    id: UUID
    email: str
    role: str
    expires_at: datetime


class Shown(TeamSummary):
    limits: Limits | None
    ai_reads_rows: bool
    people: list[Person]
    invites: list[Invite]


class Invited(BaseModel):
    link: str
    emailed: bool


def pro_team(team_id: SQLColumnExpression[UUID] | UUID) -> ColumnElement[bool]:
    """A team is pro while one of its owners is."""
    return exists().where(
        TeamMember.team_id == team_id,
        TeamMember.role == "owner",
        TeamMember.user_id == User.id,
        User.plan == "pro",
    )


async def is_pro(session: AsyncSession, team_id: UUID) -> bool:
    return bool(await session.scalar(select(pro_team(team_id))))


async def find_team(
    session: AsyncSession, team_id: UUID, user_id: UUID, needed: Role, *, lock: bool = False
) -> tuple[Team, Role]:
    """The team and the person's role in it. Every route goes through here.

    With `lock`, the team row is locked until the transaction ends. The role is read in a new
    statement after that, because a request that had to wait must see what changed meanwhile.
    """
    if lock:
        await session.execute(select(Team.id).where(Team.id == team_id).with_for_update())
    found = (
        await session.execute(
            select(Team, TeamMember.role)
            .join(TeamMember, TeamMember.team_id == Team.id)
            .where(Team.id == team_id, TeamMember.user_id == user_id)
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if found is None:
        raise HTTPException(404, NOT_FOUND)
    team, role = found
    assert role in ROLES
    if RANK[role] < RANK[needed]:
        raise HTTPException(403, NOT_ALLOWED)
    return team, role


async def role_of(session: AsyncSession, team_id: UUID, user_id: UUID) -> str | None:
    return await session.scalar(
        select(TeamMember.role).where(TeamMember.team_id == team_id, TeamMember.user_id == user_id)
    )


def open_invite(team_id: UUID) -> ColumnElement[bool]:
    return (TeamInvite.team_id == team_id) & (TeamInvite.expires_at > func.now())


async def count_people(session: AsyncSession, team_id: UUID) -> int:
    count = select(func.count()).where(TeamMember.team_id == team_id)
    return await session.scalar(count) or 0


async def check_invite_room(session: AsyncSession, team_id: UUID, settings: Settings) -> None:
    """An open invite holds a place in a free team. Call with the team locked."""
    if await is_pro(session, team_id):
        return
    invited = await session.scalar(select(func.count()).where(open_invite(team_id)))
    limit = settings.free_team_people
    if await count_people(session, team_id) + (invited or 0) >= limit:
        raise HTTPException(
            409,
            f"A free team holds {limit} people, counting open invites. "
            "Upgrade to Pro, or remove a person or an invite.",
        )


async def check_join_room(session: AsyncSession, team_id: UUID, settings: Settings) -> None:
    """Only the people count here, or open invites could keep each other out for good."""
    if await is_pro(session, team_id):
        return
    limit = settings.free_team_people
    if await count_people(session, team_id) >= limit:
        raise HTTPException(409, f"A free team holds {limit} people, and this one is full.")


async def keep_an_owner(session: AsyncSession, team_id: UUID) -> None:
    owners = await session.scalar(
        select(func.count()).where(TeamMember.team_id == team_id, TeamMember.role == "owner")
    )
    if owners == 1:
        raise HTTPException(409, LAST_OWNER)


@router.get("")
async def list_teams(user: CurrentUser, session: Session) -> list[TeamSummary]:
    rows = await session.execute(
        select(Team.id, Team.name, TeamMember.role, pro_team(Team.id).correlate(Team))
        .join(TeamMember, TeamMember.team_id == Team.id)
        .where(TeamMember.user_id == user.id)
        .order_by(Team.created_at, Team.id)
    )
    return [TeamSummary(id=id, name=name, role=role, pro=pro) for id, name, role, pro in rows]


@router.post("", status_code=201)
async def create_team(body: TeamName, user: CurrentUser, session: Session) -> TeamSummary:
    team = Team(name=body.name)
    session.add(team)
    await session.flush()
    session.add(TeamMember(team_id=team.id, user_id=user.id, role="owner"))
    pro = user.plan == "pro"
    await session.commit()
    return TeamSummary(id=team.id, name=team.name, role="owner", pro=pro)


@router.get("/{team_id}")
async def show_team(
    team_id: UUID, user: CurrentUser, session: Session, settings: AppSettings
) -> Shown:
    team, role = await find_team(session, team_id, user.id, "viewer")
    pro = await is_pro(session, team_id)
    people = await session.execute(
        select(User.id, User.name, User.email, TeamMember.role)
        .join(TeamMember, TeamMember.user_id == User.id)
        .where(TeamMember.team_id == team_id)
        .order_by(TeamMember.created_at, User.email)
    )
    invites: list[TeamInvite] = []
    if role == "owner":
        invites = list(
            await session.scalars(
                select(TeamInvite).where(open_invite(team_id)).order_by(TeamInvite.created_at)
            )
        )
    return Shown(
        id=team.id,
        name=team.name,
        role=role,
        pro=pro,
        limits=None
        if pro
        else Limits(people=settings.free_team_people, boards=settings.free_team_boards),
        ai_reads_rows=team.ai_reads_rows,
        people=[
            Person(user_id=id, name=name, email=email, role=theirs)
            for id, name, email, theirs in people
        ],
        invites=[
            Invite(id=row.id, email=row.email, role=row.role, expires_at=row.expires_at)
            for row in invites
        ],
    )


@router.post("/{team_id}", status_code=204)
async def rename_team(team_id: UUID, body: TeamName, user: CurrentUser, session: Session) -> None:
    team, _ = await find_team(session, team_id, user.id, "owner", lock=True)
    team.name = body.name
    await session.commit()


@router.delete("/{team_id}", status_code=204)
async def delete_team(team_id: UUID, user: CurrentUser, session: Session) -> None:
    team, _ = await find_team(session, team_id, user.id, "owner", lock=True)
    await session.delete(team)
    await session.commit()


def invite_mail(settings: Settings, to: str, inviter: str, link: str) -> Mail:
    # Not the team's name: the sender picks it, so it could say anything to a stranger.
    text = (
        f"{inviter} invites you to join a team on {settings.app_name}:\n\n{link}\n\n"
        "Sign in with this email address to accept. The link is valid for 7 days and works once.\n"
        "If you do not know the sender, ignore this email.\n"
    )
    return Mail(
        sender=settings.email_from,
        to=to,
        subject=f"{settings.app_name}: You are invited to a team",
        text=text,
    )


async def may_email(
    session: AsyncSession, user_id: UUID, mailer: Sender, settings: Settings
) -> bool:
    """Whether this person's invite may be emailed. A yes is counted against their day.

    Locks the account, so parallel invites in two teams cannot both take the last send. Call
    with the team already locked: everything that takes both locks takes the team's first.
    """
    user = await lock_user(session, User.id == user_id)
    if user is None or user.email_confirmed_at is None:
        return False
    # The outbox only writes to disk, so it reaches nobody.
    if isinstance(mailer, Outbox):
        return True
    mine = InviteEmail.user_id == user_id
    day_ago = func.now() - timedelta(days=1)
    sent = await session.scalar(select(func.count()).where(mine, InviteEmail.created_at > day_ago))
    if (sent or 0) >= settings.invite_emails_a_day:
        return False
    await session.execute(delete(InviteEmail).where(mine, InviteEmail.created_at <= day_ago))
    session.add(InviteEmail(user_id=user_id))
    return True


async def send_invite(mailer: Sender, message: Mail) -> bool:
    """True when a real sender has taken the email."""
    return await deliver(mailer, message) and not isinstance(mailer, Outbox)


@router.post("/{team_id}/invites", status_code=201)
async def invite(
    team_id: UUID,
    body: NewInvite,
    request: Request,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
) -> Invited:
    await find_team(session, team_id, user.id, "owner", lock=True)
    member = await session.scalar(
        select(TeamMember.user_id)
        .join(User, User.id == TeamMember.user_id)
        .where(TeamMember.team_id == team_id, User.email == body.email)
    )
    if member is not None:
        raise HTTPException(409, ALREADY_IN)
    same = (TeamInvite.team_id == team_id) & (TeamInvite.email == body.email)
    # A new link for an open invite takes no new place, even in a full team.
    held = await session.scalar(select(TeamInvite.id).where(same, open_invite(team_id)))
    if held is None:
        await check_invite_room(session, team_id, settings)
    await session.execute(delete(TeamInvite).where(same))
    token = secrets.token_urlsafe(32)
    session.add(
        TeamInvite(
            team_id=team_id,
            email=body.email,
            role=body.role,
            token_hash=digest(token),
            expires_at=datetime.now(UTC) + INVITE_LIFETIME,
        )
    )
    # In the fragment, which no server and no log sees.
    link = f"{settings.web_origin}/invite#token={token}"
    message = invite_mail(settings, body.email, user.email, link)
    mailer: Sender | None = request.app.state.email
    if mailer is not None and not await may_email(session, user.id, mailer, settings):
        mailer = None
    # Sent after the commit, so no lock is held while the platform answers.
    await session.commit()
    emailed = mailer is not None and await send_invite(mailer, message)
    return Invited(link=link, emailed=emailed)


@router.delete("/{team_id}/invites/{invite_id}", status_code=204)
async def remove_invite(
    team_id: UUID, invite_id: UUID, user: CurrentUser, session: Session
) -> None:
    await find_team(session, team_id, user.id, "owner", lock=True)
    removed = await session.scalar(
        delete(TeamInvite)
        .where(TeamInvite.id == invite_id, TeamInvite.team_id == team_id)
        .returning(TeamInvite.id)
    )
    if removed is None:
        raise HTTPException(404, NO_INVITE)
    await session.commit()


@router.post("/invites/accept")
async def accept(
    body: Code, user: CurrentUser, session: Session, settings: AppSettings
) -> TeamSummary:
    valid = (TeamInvite.token_hash == digest(body.token)) & (TeamInvite.expires_at > func.now())
    found = (
        await session.execute(select(TeamInvite.team_id, TeamInvite.email).where(valid))
    ).one_or_none()
    if found is None:
        raise HTTPException(400, INVITE_USED)
    team_id, email = found
    if email != user.email:
        raise HTTPException(403, OTHER_ADDRESS)
    await session.execute(select(Team.id).where(Team.id == team_id).with_for_update())
    # Read again: it may have been used, replaced or removed while this request waited.
    invite = await session.scalar(select(TeamInvite).where(valid))
    if invite is None:
        raise HTTPException(400, INVITE_USED)
    role = await role_of(session, team_id, user.id)
    if role is None:
        await check_join_room(session, team_id, settings)
        role = invite.role
        session.add(TeamMember(team_id=team_id, user_id=user.id, role=role))
    await session.delete(invite)
    team, role = await find_team(session, team_id, user.id, "viewer")
    pro = await is_pro(session, team_id)
    await session.commit()
    return TeamSummary(id=team.id, name=team.name, role=role, pro=pro)


@router.post("/{team_id}/people/{user_id}", status_code=204)
async def change_role(
    team_id: UUID, user_id: UUID, body: NewRole, user: CurrentUser, session: Session
) -> None:
    await find_team(session, team_id, user.id, "owner", lock=True)
    person = await session.get(TeamMember, (team_id, user_id), populate_existing=True)
    if person is None:
        raise HTTPException(404, NO_PERSON)
    if person.role == "owner" and body.role != "owner":
        await keep_an_owner(session, team_id)
    person.role = body.role
    await session.commit()


@router.delete("/{team_id}/people/{user_id}", status_code=204)
async def remove_person(
    team_id: UUID,
    user_id: UUID,
    user: CurrentUser,
    session: Session,
    tell: Teller,
    tell_books: BookTeller,
) -> None:
    # Anyone may leave; only an owner removes someone else.
    needed: Role = "viewer" if user_id == user.id else "owner"
    await find_team(session, team_id, user.id, needed, lock=True)
    role = await role_of(session, team_id, user_id)
    if role is None:
        raise HTTPException(404, NO_PERSON)
    if role == "owner":
        await keep_an_owner(session, team_id)
    theirs = await session.scalars(
        delete(CardPerson)
        .where(
            CardPerson.user_id == user_id,
            CardPerson.card_id == Card.id,
            Card.board_id == Board.id,
            Board.team_id == team_id,
        )
        .returning(Card.board_id)
    )
    # A rule that assigns them would have no one to assign to.
    ruled = await session.scalars(
        delete(BoardRule)
        .where(
            BoardRule.user_id == user_id,
            BoardRule.board_id == Board.id,
            Board.team_id == team_id,
        )
        .returning(BoardRule.board_id)
    )
    boards = set(theirs) | set(ruled)
    books = await drop_person(session, team_id, user_id)
    await session.execute(
        delete(TeamMember).where(TeamMember.team_id == team_id, TeamMember.user_id == user_id)
    )
    await session.commit()
    tell(team_id, *boards)
    tell_books(team_id, *books)
