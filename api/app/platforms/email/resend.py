"""Resend, sending one email. Docs: https://resend.com/docs/api-reference/emails/send-email"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.platforms import Platform, call, read_settings
from app.platforms.email import Email, Sender

PLATFORM = Platform(
    name="Resend",
    kind="backend",
    docs="https://resend.com/docs/api-reference/emails/send-email",
    tested="fake",
)
URL = "https://api.resend.com/emails"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    resend_api_key: SecretStr


@dataclass(frozen=True)
class Resend:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, email: Email) -> None:
        request = self.http.build_request(
            "POST",
            URL,
            json={
                "from": email.sender,
                "to": [email.to],
                "subject": email.subject,
                "text": email.text,
            },
            headers={"Authorization": f"Bearer {self.settings.resend_api_key.get_secret_value()}"},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Sender:
    return Resend(http, read_settings(Settings))
