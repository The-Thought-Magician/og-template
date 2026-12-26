"""What the assistant tests share."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from app.auth import digest
from app.models import (
    AssistantAction,
    AssistantConversation,
    LoginSession,
    MailMessage,
    User,
)
from app.platforms.email import Email

OWNER = "owner@example.com"


async def add_user(app: FastAPI, email: str, confirmed: bool = True) -> UUID:
    async with app.state.sessions.begin() as session:
        user = User(email=email, email_confirmed_at=datetime.now(UTC) if confirmed else None)
        session.add(user)
        await session.flush()
        session.add(
            LoginSession(
                token_hash=digest(email),
                user_id=user.id,
                expires_at=datetime(2100, 1, 1, tzinfo=UTC),
            )
        )
        return user.id


def sign_in(client: AsyncClient, email: str) -> None:
    client.cookies.set("session", email)


class Outside:
    """Records what left the computer."""

    reply_headers = True

    def __init__(self) -> None:
        self.sent: list[Email] = []
        self.error: BaseException | None = None

    async def send(self, email: Email) -> None:
        if self.error:
            raise self.error
        self.sent.append(email)


async def new_conversation(app: FastAPI, owner: UUID, tainted: bool = False) -> UUID:
    async with app.state.sessions.begin() as session:
        row = AssistantConversation(user_id=owner, system="s", tainted=tainted)
        session.add(row)
        await session.flush()
        return row.id


async def actions(app: FastAPI) -> list[AssistantAction]:
    async with app.state.sessions() as session:
        return list(
            await session.scalars(select(AssistantAction).order_by(AssistantAction.position))
        )


async def rows[T](app: FastAPI, model: type[T]) -> list[T]:
    async with app.state.sessions() as session:
        return list(await session.scalars(select(model)))


async def mail(
    app: FastAPI, raw: bytes, sender: str = "eve@evil.example", subject: str = "s"
) -> UUID:
    async with app.state.sessions.begin() as session:
        row = MailMessage(
            source="t", source_id=str(uuid4()), recipients=[OWNER], sender=sender,
            subject=subject, raw=raw,
        )  # fmt: skip
        session.add(row)
        await session.flush()
        return row.id
