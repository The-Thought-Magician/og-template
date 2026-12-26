"""Zoho ZeptoMail, sent through its email call."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.email import Email, Sender, mailbox

PLATFORM = Platform(
    name="ZeptoMail",
    kind="backend",
    docs="https://www.zoho.com/zeptomail/help/api/email-sending.html",
    tested="fake",
)


class Settings(PlatformSettings):
    zeptomail_api_key: SecretStr


@dataclass(frozen=True)
class ZeptoMail:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, email: Email) -> None:
        key = self.settings.zeptomail_api_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://cpaas.zoho.com/v1.1/email",
            json={
                "from": mailbox(email.sender, "address", "name"),
                "to": [{"email_address": mailbox(email.to, "address", "name")}],
                "subject": email.subject,
                "textbody": email.text,
            },
            headers={
                "Authorization": f"Zoho-enczapikey {key}",
            },
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Sender:
    return ZeptoMail(http, Settings.read())
