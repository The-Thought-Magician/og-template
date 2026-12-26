"""SMTP to any mail server, with STARTTLS."""

import asyncio
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage

import httpx
from pydantic import SecretStr

from app.platforms import PlatformError, PlatformSettings
from app.platforms.email import Email, Sender, to_message

PLATFORM = None
TIMEOUT = 10


class Settings(PlatformSettings):
    smtp_host: str
    smtp_port: int = 587
    smtp_username: str
    smtp_password: SecretStr


@dataclass(frozen=True)
class Smtp:
    settings: Settings

    async def send(self, email: Email) -> None:
        await asyncio.to_thread(self._deliver, to_message(email))

    def _deliver(self, message: EmailMessage) -> None:
        try:
            with smtplib.SMTP(
                self.settings.smtp_host, self.settings.smtp_port, timeout=TIMEOUT
            ) as server:
                server.starttls(context=ssl.create_default_context())
                server.login(
                    self.settings.smtp_username, self.settings.smtp_password.get_secret_value()
                )
                server.send_message(message)
        except (smtplib.SMTPException, OSError) as error:
            # The exception text can hold addresses, so only its type is kept.
            raise PlatformError("SMTP", code=type(error).__name__) from None


def connect(http: httpx.AsyncClient) -> Sender:
    return Smtp(Settings.read())
