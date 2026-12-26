"""Postmark, sent through its single email call."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.email import Email, Sender

PLATFORM = Platform(
    name="Postmark",
    kind="backend",
    docs="https://postmarkapp.com/developer/api/email-api",
    tested="fake",
)


class Settings(PlatformSettings):
    postmark_api_key: SecretStr


@dataclass(frozen=True)
class Postmark:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, email: Email) -> None:
        request = self.http.build_request(
            "POST",
            "https://api.postmarkapp.com/email",
            json={
                "From": email.sender,
                "To": email.to,
                "Subject": email.subject,
                "TextBody": email.text,
            },
            headers={
                "Accept": "application/json",
                "X-Postmark-Server-Token": self.settings.postmark_api_key.get_secret_value(),
            },
        )
        response = await call(PLATFORM.name, self.http, request)
        # Postmark answers 200 with ErrorCode 0 on success, and another code when it refused.
        if read_answer(PLATFORM.name, response, "ErrorCode") != 0:
            raise PlatformError(PLATFORM.name, response.status_code, "error_code")


def connect(http: httpx.AsyncClient) -> Sender:
    return Postmark(http, Settings.read())
