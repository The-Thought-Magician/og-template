"""The development default: each email is written as an .eml file in the EMAIL_OUTBOX folder."""

import asyncio
import uuid
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.platforms import read_settings
from app.platforms.email import Email, Sender, to_message

PLATFORM = None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    email_outbox: str = "outbox"


@dataclass(frozen=True)
class Outbox:
    folder: Path

    async def send(self, email: Email) -> None:
        await asyncio.to_thread(self._write, to_message(email))

    def _write(self, message: EmailMessage) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / f"{uuid.uuid4().hex}.eml").write_bytes(message.as_bytes())


def connect(http: httpx.AsyncClient) -> Sender:
    return Outbox(Path(read_settings(Settings).email_outbox))
