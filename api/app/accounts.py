import asyncio
import logging
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import (
    Account,
    CurrentUser,
    Email,
    account,
    digest,
    lock_user,
    passwords,
    start_session,
)
from app.config import AppSettings, Settings
from app.db import Session
from app.models import EmailLink, LoginFailure, LoginSession, User
from app.platforms import PlatformError
from app.platforms.captcha import Checker
from app.platforms.email import Email as Mail
from app.platforms.email import Sender

router = APIRouter(prefix="/api/auth")
logger = logging.getLogger(__name__)

# Each purpose: how long the link works, how long that is in words, and the email wording.
LIFETIME = {"reset": timedelta(hours=1), "confirm": timedelta(hours=24)}
VALID_FOR = {"reset": "1 hour", "confirm": "24 hours"}
ACTION = {"reset": "reset your password", "confirm": "confirm your email"}
LINK_USED = "That link has been used or has expired."
NOT_SET_UP = "Email is not set up yet."


class Signup(BaseModel):
    email: Email
    password: str = Field(min_length=8, max_length=128)
    captcha: str | None = Field(default=None, max_length=8192)


class Address(BaseModel):
    email: Email


class Code(BaseModel):
    token: str


class Reset(BaseModel):
    token: str
    password: str = Field(min_length=8, max_length=128)


def link_mail(settings: Settings, to: str, purpose: str, token: str) -> Mail:
    link = f"{settings.web_origin}/{purpose}#token={token}"
    text = (
        f"Use this link to {ACTION[purpose]} for {settings.app_name}:\n\n{link}\n\n"
        f"The link is valid for {VALID_FOR[purpose]} and works once.\n"
        "If this was not you, ignore this email.\n"
    )
    return Mail(
        sender=settings.email_from,
        to=to,
        subject=f"{settings.app_name}: {ACTION[purpose].capitalize()}",
        text=text,
    )


async def deliver(mailer: Sender, message: Mail) -> bool:
    """False when the sender would not take the email."""
    try:
        await mailer.send(message)
    except PlatformError as error:
        # Never the address or the link: the platform, status and code are enough to find the cause.
        logger.warning(
            "Email was not sent: platform=%s status=%s code=%s",
            error.platform,
            error.http_status,
            error.code,
        )
        return False
    return True


async def new_link(session: AsyncSession, user_id: UUID, purpose: str) -> str:
    token = secrets.token_urlsafe(32)
    session.add(
        EmailLink(
            token_hash=digest(token),
            user_id=user_id,
            purpose=purpose,
            expires_at=datetime.now(UTC) + LIFETIME[purpose],
        )
    )
    return token


async def sent_recently(session: AsyncSession, user_id: UUID, purpose: str) -> bool:
    # Called with the account row locked, so parallel requests see each other's links.
    recent = await session.scalar(
        select(EmailLink.token_hash)
        .where(
            EmailLink.user_id == user_id,
            EmailLink.purpose == purpose,
            EmailLink.created_at > func.now() - timedelta(minutes=1),
        )
        .limit(1)
    )
    return recent is not None


async def use_link(session: AsyncSession, token: str, purpose: str) -> User:
    """Uses a link once and returns its account. The caller commits."""
    digested = digest(token)
    valid = (EmailLink.token_hash == digested) & (EmailLink.purpose == purpose)
    owner = await session.scalar(
        select(EmailLink.user_id).where(valid, EmailLink.expires_at > func.now())
    )
    if owner is None:
        raise HTTPException(400, LINK_USED)
    user = await lock_user(session, User.id == owner)
    # Deleting in the same statement that checks the link lets only one parallel use succeed.
    used = await session.scalar(
        delete(EmailLink)
        .where(valid, EmailLink.expires_at > func.now())
        .returning(EmailLink.user_id)
    )
    if user is None or used is None:
        await session.rollback()
        raise HTTPException(400, LINK_USED)
    await session.execute(
        delete(EmailLink).where(EmailLink.user_id == user.id, EmailLink.purpose == purpose)
    )
    return user


async def send_reset(app: FastAPI, mailer: Sender, email: str) -> None:
    # Runs after the answer, so the answer takes the same time for known and unknown emails.
    async with app.state.sessions.begin() as session:
        user = await lock_user(session, User.email == email)
        if user is None or await sent_recently(session, user.id, "reset"):
            return
        token = await new_link(session, user.id, "reset")
        message = link_mail(app.state.settings, user.email, "reset", token)
    await deliver(mailer, message)


async def check_captcha(checker: Checker | None, token: str | None) -> None:
    """Runs before anything is stored. When the service cannot answer, nobody signs up."""
    if checker is None:
        return
    if not token:
        raise HTTPException(400, "Complete the captcha and try again.")
    try:
        passed = await checker.passed(token)
    except PlatformError as error:
        logger.warning(
            "Captcha not checked: platform=%s status=%s code=%s",
            error.platform,
            error.http_status,
            error.code,
        )
        raise HTTPException(503, "The captcha check is unavailable. Try again later.") from None
    if not passed:
        raise HTTPException(400, "The captcha was not accepted. Try again.")


@router.post("/signup", status_code=201)
async def signup(
    body: Signup,
    request: Request,
    response: Response,
    session: Session,
    settings: AppSettings,
    background: BackgroundTasks,
) -> Account:
    await check_captcha(request.app.state.captcha, body.captcha)
    password_hash = await asyncio.to_thread(passwords.hash, body.password)
    user = User(email=body.email, password_hash=password_hash)
    session.add(user)
    try:
        await session.flush()
    except IntegrityError as error:
        raise HTTPException(409, "That email is already in use.") from error
    mailer = request.app.state.email
    if mailer is not None:
        token = await new_link(session, user.id, "confirm")
        background.add_task(deliver, mailer, link_mail(settings, user.email, "confirm", token))
    await start_session(session, user, settings, response)
    return await account(session, user, settings)


@router.post("/forgot", status_code=202)
async def forgot(body: Address, request: Request, background: BackgroundTasks) -> None:
    mailer = request.app.state.email
    if mailer is None:
        raise HTTPException(503, NOT_SET_UP)
    background.add_task(send_reset, request.app, mailer, body.email)


@router.post("/reset", status_code=204)
async def reset(body: Reset, session: Session) -> None:
    password_hash = await asyncio.to_thread(passwords.hash, body.password)
    user = await use_link(session, body.token, "reset")
    user.password_hash = password_hash
    if user.email_confirmed_at is None:
        user.email_confirmed_at = datetime.now(UTC)
    await session.execute(delete(LoginSession).where(LoginSession.user_id == user.id))
    await session.execute(delete(LoginFailure).where(LoginFailure.email == user.email))
    await session.commit()


@router.post("/confirm", status_code=204)
async def confirm(body: Code, session: Session) -> None:
    user = await use_link(session, body.token, "confirm")
    if user.email_confirmed_at is None:
        user.email_confirmed_at = datetime.now(UTC)
    await session.commit()


@router.post("/confirm/resend", status_code=202)
async def resend(
    user: CurrentUser,
    request: Request,
    session: Session,
    settings: AppSettings,
    background: BackgroundTasks,
) -> None:
    mailer = request.app.state.email
    if mailer is None:
        raise HTTPException(503, NOT_SET_UP)
    await lock_user(session, User.id == user.id)
    if user.email_confirmed_at is not None:
        raise HTTPException(409, "Your email is already confirmed.")
    if await sent_recently(session, user.id, "confirm"):
        raise HTTPException(429, "We sent an email a minute ago. Try again in a minute.")
    token = await new_link(session, user.id, "confirm")
    await session.commit()
    background.add_task(deliver, mailer, link_mail(settings, user.email, "confirm", token))
