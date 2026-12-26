"""The development default: each email is written as an .eml file in the EMAIL_OUTBOX folder."""

import asyncio
import uuid
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import ClassVar

import httpx

from app.platforms import PlatformSettings
from app.platforms.email import Email, Sender, to_message

PLATFORM = None


class Settings(PlatformSettings):
    email_outbox: str = "outbox"


@dataclass(frozen=True)
class Outbox:
    reply_headers: ClassVar[bool] = True
    folder: Path

    async def send(self, email: Email) -> None:
        await asyncio.to_thread(self._write, to_message(email))

    def _write(self, message: EmailMessage) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / f"{uuid.uuid4().hex}.eml").write_bytes(message.as_bytes())


def connect(http: httpx.AsyncClient) -> Sender:
    return Outbox(Path(Settings.read().email_outbox))
