"""Live updates: tells a user's open pages that something of theirs changed.

An event holds a kind and an id, never content: the page then reads from the API as usual.
Presence (app/presence.py) is the one exception: it is passed on and never stored.
Publish after the database commit. A failure is logged and never fails the work that was done.
Off until REALTIME_PROVIDER names a platform in app/platforms/realtime/.
"""

import asyncio
import logging
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, StringConstraints

from app.auth import CurrentUser
from app.platforms import PlatformError, connect
from app.platforms.realtime import Message, Realtime, SignedSubscriptions

router = APIRouter(prefix="/api/realtime")
logger = logging.getLogger(__name__)

# A request waits for its own publish, so this is short.
TIMEOUT = 2.0
EVENT = "changed"
Kind = Literal["files", "account", "assistant", "board", "book"]


@dataclass(frozen=True)
class Live:
    platform: Realtime | None = None

    async def changed(self, user_id: UUID, kind: Kind, id: UUID) -> None:
        if self.platform is None:
            return
        channel = self.platform.user_channel(str(user_id))
        await self._guarded(self.platform.publish(channel, EVENT, {"kind": kind, "id": str(id)}))

    async def present(self, user_ids: list[UUID], data: dict[str, str]) -> None:
        """Presence goes to each of these people's own channels, and is never stored."""
        if self.platform is None:
            return
        messages = [
            Message(self.platform.user_channel(str(user)), EVENT, data) for user in user_ids
        ]
        await self._guarded(self.platform.publish_many(messages))

    async def _guarded(self, send: Coroutine[Any, Any, None]) -> None:
        try:
            async with asyncio.timeout(TIMEOUT):
                await send
        except PlatformError as error:
            logger.warning(
                "Live update not sent: platform=%s status=%s code=%s",
                error.platform,
                error.http_status,
                error.code,
            )
        except Exception as error:  # The work is already saved, whatever went wrong here.
            logger.warning("Live update not sent: %s", type(error).__name__)


def configured(name: str | None, http: httpx.AsyncClient) -> Live:
    return Live(connect("realtime", name, http, Realtime) if name else None)


def platform_of(request: Request) -> Realtime:
    return request.app.state.live.platform


class Subscribe(BaseModel):
    # Only digits and one dot: it becomes part of the text that is signed.
    socket_id: Annotated[str, StringConstraints(pattern=r"^[0-9]+\.[0-9]+$")]
    channel_name: str


@router.get("")
async def connection(request: Request, user: CurrentUser) -> dict[str, str]:
    platform = platform_of(request)
    return await platform.connection(platform.user_channel(str(user.id)))


@router.post("/auth")
async def sign(body: Subscribe, request: Request, user: CurrentUser) -> dict[str, str]:
    platform = platform_of(request)
    if not isinstance(platform, SignedSubscriptions):
        raise HTTPException(404, "Not Found")
    if body.channel_name != platform.user_channel(str(user.id)):
        raise HTTPException(403, "That channel is not yours.")
    return platform.sign(body.socket_id, body.channel_name)
