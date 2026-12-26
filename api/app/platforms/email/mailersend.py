"""MailerSend, sent through its email call."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.email import Email, Sender, mailbox

PLATFORM = Platform(
    name="MailerSend",
    kind="backend",
    docs="https://developers.mailersend.com/api/v1/email.html",
    tested="fake",
)


class Settings(PlatformSettings):
    mailersend_api_key: SecretStr


@dataclass(frozen=True)
class MailerSend:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, email: Email) -> None:
        request = self.http.build_request(
            "POST",
            "https://api.mailersend.com/v1/email",
            json={
                "from": mailbox(email.sender, "email", "name"),
                "to": [{"email": email.to}],
                "subject": email.subject,
                "text": email.text,
            },
            headers={
                "Authorization": f"Bearer {self.settings.mailersend_api_key.get_secret_value()}"
            },
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Sender:
    return MailerSend(http, Settings.read())
