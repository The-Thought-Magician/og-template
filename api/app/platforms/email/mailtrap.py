"""Mailtrap, sent through its transactional send API."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.email import Email, Sender, mailbox

PLATFORM = Platform(
    name="Mailtrap",
    kind="backend",
    docs="https://docs.mailtrap.io/developers/email-sending/transactional/send-transactional-email.md",
    tested="fake",
)


class Settings(PlatformSettings):
    mailtrap_api_key: SecretStr


@dataclass(frozen=True)
class Mailtrap:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, email: Email) -> None:
        request = self.http.build_request(
            "POST",
            "https://send.api.mailtrap.io/api/send",
            json={
                "from": mailbox(email.sender, "email", "name"),
                "to": [{"email": email.to}],
                "subject": email.subject,
                "text": email.text,
            },
            headers={
                "Authorization": f"Bearer {self.settings.mailtrap_api_key.get_secret_value()}"
            },
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Sender:
    return Mailtrap(http, Settings.read())
