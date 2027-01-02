import asyncio
import hashlib
import secrets
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from pwdlib import PasswordHash
from pydantic import AfterValidator, BaseModel, EmailStr, Field
from sqlalchemy import ColumnElement, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import AppSettings, Settings
from app.db import Session
from app.models import LoginFailure, LoginSession, User
from app.usage import daily_limit, used_today

passwords = PasswordHash.recommended()
# Checked when the email is unknown or has no password, so login takes as long as a wrong password.
UNKNOWN_HASH = passwords.hash(secrets.token_urlsafe())
FAILURE_LIMIT = 10
FAILURE_WINDOW = timedelta(minutes=15)

router = APIRouter(prefix="/api/auth")

Email = Annotated[EmailStr, AfterValidator(str.lower)]
Token = Annotated[str | None, Cookie(alias="session")]
# These turn the reading order around, so a name could show as something else. Joiners such as
# U+200D stay allowed: Indian languages and emoji need them.
OVERRIDES = frozenset(map(chr, (*range(0x202A, 0x202F), *range(0x2066, 0x206A))))


def readable(name: str) -> str:
    if not name.strip() or any(unicodedata.category(c) in ("Cc", "Cs") for c in name):
        raise ValueError("Use a name made of ordinary characters.")
    return name


def trimmed(name: str) -> str:
    """A name of a person or a team. Empty stays empty."""
    name = name.strip()
    if len(name) > 80:
        raise ValueError("Use at most 80 characters.")
    # Only spaces and invisible characters would show as nothing.
    if name and all(unicodedata.category(c)[0] in "CZ" for c in name):
        raise ValueError("Use a name made of ordinary characters.")
    if OVERRIDES.intersection(name):
        raise ValueError("Use a name made of ordinary characters.")
    return readable(name) if name else name


Name = Annotated[str, AfterValidator(trimmed)]


class Naming(BaseModel):
    name: Name


class Login(BaseModel):
    email: Email
    password: str = Field(max_length=128)


class Account(BaseModel):
    id: UUID
    email: str
    name: str | None
    email_confirmed: bool
    plan: str
    used_today: int
    daily_limit: int
    # Whether this account is shown the Assistant page.
    assistant: bool
    # Whether this account is shown the Errors page (ERRORS_ENABLED and the owner's email only).
    errors: bool = False


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def current_user(session: Session, token: Token = None) -> User:
    user = None
    if token:
        user = await session.scalar(
            select(User)
            .join(LoginSession, LoginSession.user_id == User.id)
            .where(LoginSession.token_hash == digest(token), LoginSession.expires_at > func.now())
        )
    if user is None:
        raise HTTPException(401, "Sign in to continue.")
    return user


CurrentUser = Annotated[User, Depends(current_user)]


def cookie_is_secure(settings: Settings) -> bool:
    return settings.web_origin.startswith("https")


async def start_session(
    session: AsyncSession, user: User, settings: Settings, response: Response
) -> None:
    token = secrets.token_urlsafe(32)
    lifetime = timedelta(days=settings.session_days)
    session.add(
        LoginSession(
            token_hash=digest(token), user_id=user.id, expires_at=datetime.now(UTC) + lifetime
        )
    )
    await session.commit()
    response.set_cookie(
        "session",
        token,
        max_age=int(lifetime.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=cookie_is_secure(settings),
    )


async def lock_user(session: AsyncSession, condition: ColumnElement[bool]) -> User | None:
    """Locks one account row until the transaction ends. Changes to an account take it first."""
    return await session.scalar(
        select(User).where(condition).with_for_update().execution_options(populate_existing=True)
    )


async def account(session: AsyncSession, user: User, settings: Settings) -> Account:
    return Account(
        id=user.id,
        email=user.email,
        name=user.name,
        email_confirmed=user.email_confirmed_at is not None,
        plan=user.plan,
        used_today=await used_today(session, user),
        daily_limit=daily_limit(user, settings),
        assistant=user.email == settings.assistant_owner and user.email_confirmed_at is not None,
        errors=settings.owner is not None
        and user.email.lower() == settings.owner
        and user.email_confirmed_at is not None,
    )


async def reserve_attempt(session: AsyncSession, email: str) -> bool:
    """Counts this attempt before the password is checked. False when the email is blocked."""
    # The lock is held until the commit, so parallel attempts for one email are counted one by one.
    await session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(email, 0))))
    await session.execute(
        delete(LoginFailure).where(
            LoginFailure.email == email, LoginFailure.created_at <= func.now() - FAILURE_WINDOW
        )
    )
    failures = await session.scalar(
        select(func.count()).select_from(LoginFailure).where(LoginFailure.email == email)
    )
    if (failures or 0) >= FAILURE_LIMIT:
        await session.commit()
        return False
    session.add(LoginFailure(email=email))
    await session.commit()
    return True


@router.post("/login")
async def login(
    body: Login, response: Response, session: Session, settings: AppSettings
) -> Account:
    if not await reserve_attempt(session, body.email):
        raise HTTPException(429, "Too many failed sign-ins. Try again in 15 minutes.")
    user = await session.scalar(select(User).where(User.email == body.email))
    stored = user.password_hash if user is not None else None
    checked = UNKNOWN_HASH if stored is None else stored
    matches = await asyncio.to_thread(passwords.verify, body.password, checked)
    if user is None or stored is None or not matches:
        raise HTTPException(401, "Wrong email or password.")
    # A reset, or a provider link that takes the account, may have run during the check.
    user = await lock_user(session, User.id == user.id)
    if user is None or user.password_hash != stored:
        raise HTTPException(401, "Wrong email or password.")
    await session.execute(delete(LoginFailure).where(LoginFailure.email == body.email))
    await session.execute(
        delete(LoginSession).where(
            LoginSession.user_id == user.id, LoginSession.expires_at <= func.now()
        )
    )
    await start_session(session, user, settings, response)
    return await account(session, user, settings)


@router.get("/me")
async def me(user: CurrentUser, session: Session, settings: AppSettings) -> Account:
    return await account(session, user, settings)


@router.post("/name")
async def set_name(
    body: Naming, user: CurrentUser, session: Session, settings: AppSettings
) -> Account:
    user.name = body.name or None
    await session.commit()
    return await account(session, user, settings)


@router.post("/logout", status_code=204)
async def logout(
    response: Response, session: Session, settings: AppSettings, token: Token = None
) -> None:
    if token:
        await session.execute(delete(LoginSession).where(LoginSession.token_hash == digest(token)))
        await session.commit()
    response.delete_cookie(
        "session", httponly=True, samesite="lax", secure=cookie_is_secure(settings)
    )
