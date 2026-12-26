"""SendGrid, sent through its Mail Send API, global or EU."""

from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.email import Email, Sender, mailbox

PLATFORM = Platform(
    name="SendGrid",
    kind="backend",
    docs="https://www.twilio.com/docs/sendgrid/api-reference/mail-send/mail-send",
    tested="fake",
)
HOSTS = {"global": "https://api.sendgrid.com", "eu": "https://api.eu.sendgrid.com"}


class Settings(PlatformSettings):
    sendgrid_api_key: SecretStr
    sendgrid_region: Literal["global", "eu"] = "global"


@dataclass(frozen=True)
class SendGrid:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, email: Email) -> None:
        host = HOSTS[self.settings.sendgrid_region]
        request = self.http.build_request(
            "POST",
            f"{host}/v3/mail/send",
            json={
                "personalizations": [{"to": [{"email": email.to}]}],
                "from": mailbox(email.sender, "email", "name"),
                "subject": email.subject,
                "content": [{"type": "text/plain", "value": email.text}],
            },
            headers={
                "Authorization": f"Bearer {self.settings.sendgrid_api_key.get_secret_value()}"
            },
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Sender:
    return SendGrid(http, Settings.read())
