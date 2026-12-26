"""Resend, sent through its emails API."""

from dataclasses import dataclass
from typing import ClassVar

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.email import Email, Sender, reply_headers

PLATFORM = Platform(
    name="Resend",
    kind="backend",
    docs="https://resend.com/docs/api-reference/emails/send-email",
    tested="fake",
)


class Settings(PlatformSettings):
    resend_api_key: SecretStr


@dataclass(frozen=True)
class Resend:
    reply_headers: ClassVar[bool] = True
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, email: Email) -> None:
        headers = reply_headers(email)
        request = self.http.build_request(
            "POST",
            "https://api.resend.com/emails",
            json={
                "from": email.sender,
                "to": [email.to],
                "subject": email.subject,
                "text": email.text,
                **({"headers": headers} if headers else {}),
            },
            headers={"Authorization": f"Bearer {self.settings.resend_api_key.get_secret_value()}"},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Sender:
    return Resend(http, Settings.read())
