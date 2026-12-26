"""Mailjet, sent through the Send API v3.1."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, basic, call, read_answer
from app.platforms.email import Email, Sender, mailbox

PLATFORM = Platform(
    name="Mailjet",
    kind="backend",
    docs="https://dev.mailjet.com/email/guides/send-api-v31/",
    tested="fake",
)


class Settings(PlatformSettings):
    mailjet_api_key: SecretStr
    mailjet_secret_key: SecretStr


@dataclass(frozen=True)
class Mailjet:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, email: Email) -> None:
        key = self.settings.mailjet_api_key.get_secret_value()
        secret = self.settings.mailjet_secret_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://api.mailjet.com/v3.1/send",
            json={
                "Messages": [
                    {
                        "From": mailbox(email.sender, "Email", "Name"),
                        "To": [mailbox(email.to, "Email", "Name")],
                        "Subject": email.subject,
                        "TextPart": email.text,
                    }
                ]
            },
            headers={"Authorization": basic(key, secret)},
        )
        response = await call(PLATFORM.name, self.http, request)
        # Mailjet answers 200 and reports each message's result in the body. One message is sent.
        if read_answer(PLATFORM.name, response, "Messages", 0, "Status") != "success":
            raise PlatformError(PLATFORM.name, response.status_code, "message_status")


def connect(http: httpx.AsyncClient) -> Sender:
    return Mailjet(http, Settings.read())
