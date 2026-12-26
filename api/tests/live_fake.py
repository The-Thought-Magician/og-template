"""A live updates platform that only writes down what it was asked to do."""

import asyncio
from collections.abc import Mapping, Sequence

from fastapi import FastAPI

from app.live import Live
from app.platforms.realtime import Member, Message


class Silent:
    """A platform whose browsers hold a token, so there is nothing to sign."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, dict[str, str]]] = []
        self.error: Exception | None = None
        self.hang = False

    def user_channel(self, user_id: str) -> str:
        return f"private-user-{user_id}"

    async def connection(self, channel: str) -> dict[str, str]:
        return {"client": "fake", "url": "ws://live.test", "channel": channel}

    async def publish(self, channel: str, event: str, data: Mapping[str, str]) -> None:
        if self.hang:
            await asyncio.sleep(3600)
        if self.error:
            raise self.error
        self.sent.append((channel, event, dict(data)))

    async def publish_many(self, messages: Sequence[Message]) -> None:
        for message in messages:
            await self.publish(message.channel, message.event, message.data)

    def kinds(self) -> list[str]:
        return [data["kind"] for _, _, data in self.sent]


class Signing(Silent):
    def sign(self, socket_id: str, channel: str, member: Member | None = None) -> dict[str, str]:
        return {"auth": f"test-key:{socket_id}:{channel}"}


def use[P: Silent](app: FastAPI, platform: P) -> P:
    app.state.live = Live(platform)
    return platform
