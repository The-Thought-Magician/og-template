"""SMTP2GO, sent through its standard email call, in the global, US, EU, EEA or AU region."""

from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.email import Email, Sender

PLATFORM = Platform(
    name="SMTP2GO",
    kind="backend",
    docs="https://developers.smtp2go.com/reference/send-standard-email.md",
    tested="fake",
)
HOSTS = {
    "global": "https://api.smtp2go.com",
    "us": "https://us-api.smtp2go.com",
    "eu": "https://eu-api.smtp2go.com",
    "eu2": "https://eu2-api.smtp2go.com",
    "au": "https://au-api.smtp2go.com",
}


class Settings(PlatformSettings):
    smtp2go_api_key: SecretStr
    smtp2go_region: Literal["global", "us", "eu", "eu2", "au"] = "global"


@dataclass(frozen=True)
class Smtp2go:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, email: Email) -> None:
        host = HOSTS[self.settings.smtp2go_region]
        request = self.http.build_request(
            "POST",
            f"{host}/v3/email/send",
            json={
                "sender": email.sender,
                "to": [email.to],
                "subject": email.subject,
                "text_body": email.text,
            },
            headers={"X-Smtp2go-Api-Key": self.settings.smtp2go_api_key.get_secret_value()},
        )
        response = await call(PLATFORM.name, self.http, request)
        # SMTP2GO answers 200 even when it fails, and counts the failures in the body.
        if read_answer(PLATFORM.name, response, "data", "failed") != 0:
            raise PlatformError(PLATFORM.name, response.status_code, "send_failed")


def connect(http: httpx.AsyncClient) -> Sender:
    return Smtp2go(http, Settings.read())
