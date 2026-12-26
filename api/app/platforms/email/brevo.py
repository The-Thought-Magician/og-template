"""Brevo, sent through its transactional email call."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.email import Email, Sender, mailbox

PLATFORM = Platform(
    name="Brevo",
    kind="backend",
    docs="https://developers.brevo.com/reference/send-transac-email.md",
    tested="fake",
)


class Settings(PlatformSettings):
    brevo_api_key: SecretStr


@dataclass(frozen=True)
class Brevo:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, email: Email) -> None:
        request = self.http.build_request(
            "POST",
            "https://api.brevo.com/v3/smtp/email",
            json={
                "sender": mailbox(email.sender, "email", "name"),
                "to": [{"email": email.to}],
                "subject": email.subject,
                "textContent": email.text,
            },
            headers={"api-key": self.settings.brevo_api_key.get_secret_value()},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Sender:
    return Brevo(http, Settings.read())
