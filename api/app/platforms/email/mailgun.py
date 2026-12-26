"""Mailgun, sent through its messages API."""

from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, basic, call
from app.platforms.email import Email, Sender

PLATFORM = Platform(
    name="Mailgun",
    kind="backend",
    docs="https://documentation.mailgun.com/docs/mailgun/api-reference/send/mailgun/messages/post-v3--domain-name--messages",
    tested="fake",
)
HOSTS = {"us": "https://api.mailgun.net", "eu": "https://api.eu.mailgun.net"}


class Settings(PlatformSettings):
    mailgun_api_key: SecretStr
    mailgun_domain: str
    mailgun_region: Literal["us", "eu"] = "us"


@dataclass(frozen=True)
class Mailgun:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, email: Email) -> None:
        host = HOSTS[self.settings.mailgun_region]
        url = f"{host}/v3/{self.settings.mailgun_domain}/messages"
        key = self.settings.mailgun_api_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            url,
            data={
                "from": email.sender,
                "to": email.to,
                "subject": email.subject,
                "text": email.text,
            },
            headers={"Authorization": basic("api", key)},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Sender:
    return Mailgun(http, Settings.read())
