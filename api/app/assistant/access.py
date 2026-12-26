"""Only the owner's confirmed account may use the assistant. To anyone else it does not exist."""

from typing import Annotated

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import Token, current_user
from app.config import AppSettings, Settings
from app.db import Session
from app.models import User


def is_owner(user: User, settings: Settings) -> bool:
    return user.email == settings.assistant_owner and user.email_confirmed_at is not None


async def find_owner(session: AsyncSession, settings: Settings) -> User | None:
    user = await session.scalar(select(User).where(User.email == settings.assistant_owner))
    return user if user is not None and is_owner(user, settings) else None


async def require_owner(session: Session, settings: AppSettings, token: Token = None) -> User:
    try:
        user = await current_user(session, token)
    except HTTPException:
        user = None
    if user is None or not is_owner(user, settings):
        raise HTTPException(404, "Not Found")
    # A route that streams must not hold a connection for as long as the answer takes.
    await session.commit()
    return user


Owner = Annotated[User, Depends(require_owner)]
