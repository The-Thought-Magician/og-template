import asyncio
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from pwdlib import PasswordHash
from pydantic import AfterValidator, BaseModel, EmailStr, Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import AppSettings, Settings
from app.db import Session
from app.models import LoginSession, User
from app.usage import daily_limit, used_today

passwords = PasswordHash.recommended()
# Checked when the email is unknown, so that login takes as long as for a wrong password.
UNKNOWN_HASH = passwords.hash(secrets.token_urlsafe())

router = APIRouter(prefix="/api/auth")

Email = Annotated[EmailStr, AfterValidator(str.lower)]
Token = Annotated[str | None, Cookie(alias="session")]


class Login(BaseModel):
    email: Email
    password: str = Field(max_length=128)


class Signup(Login):
    password: str = Field(min_length=8, max_length=128)


class Account(BaseModel):
    id: UUID
    email: str
    plan: str
    used_today: int
    daily_limit: int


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


async def account(session: AsyncSession, user: User, settings: Settings) -> Account:
    return Account(
        id=user.id,
        email=user.email,
        plan=user.plan,
        used_today=await used_today(session, user),
        daily_limit=daily_limit(user, settings),
    )


@router.post("/signup", status_code=201)
async def signup(
    body: Signup, response: Response, session: Session, settings: AppSettings
) -> Account:
    password_hash = await asyncio.to_thread(passwords.hash, body.password)
    user = User(email=body.email, password_hash=password_hash)
    session.add(user)
    try:
        await session.flush()
    except IntegrityError as error:
        raise HTTPException(409, "That email is already in use.") from error
    await start_session(session, user, settings, response)
    return await account(session, user, settings)


@router.post("/login")
async def login(
    body: Login, response: Response, session: Session, settings: AppSettings
) -> Account:
    user = await session.scalar(select(User).where(User.email == body.email))
    password_hash = UNKNOWN_HASH if user is None else user.password_hash
    matches = await asyncio.to_thread(passwords.verify, body.password, password_hash)
    if user is None or not matches:
        raise HTTPException(401, "Wrong email or password.")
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
