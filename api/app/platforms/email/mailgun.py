"""Mailgun, sending one message. Docs: https://documentation.mailgun.com/docs/mailgun/api-reference/send/mailgun/messages/post-v3--domain-name--messages"""

import base64
from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.platforms import Platform, call, read_settings
from app.platforms.email import Email, Sender

PLATFORM = Platform(
    name="Mailgun",
    kind="backend",
    docs="https://documentation.mailgun.com/docs/mailgun/api-reference/send/mailgun/messages/post-v3--domain-name--messages",
    tested="fake",
)
BASES = {"us": "https://api.mailgun.net", "eu": "https://api.eu.mailgun.net"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    mailgun_api_key: SecretStr
    mailgun_domain: str
    mailgun_region: Literal["us", "eu"] = "us"


@dataclass(frozen=True)
class Mailgun:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, email: Email) -> None:
        key = self.settings.mailgun_api_key.get_secret_value()
        token = base64.b64encode(f"api:{key}".encode()).decode()
        url = f"{BASES[self.settings.mailgun_region]}/v3/{self.settings.mailgun_domain}/messages"
        request = self.http.build_request(
            "POST",
            url,
            data={
                "from": email.sender,
                "to": email.to,
                "subject": email.subject,
                "text": email.text,
            },
            headers={"Authorization": f"Basic {token}"},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Sender:
    return Mailgun(http, read_settings(Settings))
