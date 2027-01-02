"""Microsoft Graph sendMail: sends as one mailbox, and the mailbox is the sender."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.email import Email, Sender

PLATFORM = Platform(
    name="Microsoft Graph mail",
    kind="backend",
    docs="https://learn.microsoft.com/en-us/graph/api/user-sendmail",
    tested="fake",
)


class Settings(PlatformSettings):
    microsoft_graph_access_token: SecretStr
    # The mailbox that sends: a user id or a user principal name, such as an address.
    microsoft_graph_user: str


@dataclass(frozen=True)
class MicrosoftGraphMail:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, email: Email) -> None:
        # Graph sends from the mailbox in the path. The sender in Email is not sent, because
        # the sendMail call has no field for it in the documented JSON form.
        token = self.settings.microsoft_graph_access_token.get_secret_value()
        # The setting goes into the path, so a slash or a question mark in it must not change the
        # address. An at sign is allowed in a path, so it stays readable.
        user = quote(self.settings.microsoft_graph_user, safe="@")
        request = self.http.build_request(
            "POST",
            f"https://graph.microsoft.com/v1.0/users/{user}/sendMail",
            json={
                "message": {
                    "subject": email.subject,
                    "body": {"contentType": "Text", "content": email.text},
                    "toRecipients": [{"emailAddress": {"address": email.to}}],
                },
            },
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        # A 202 answer means the request was accepted, not that the mail was delivered.
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Sender:
    return MicrosoftGraphMail(http, Settings.read())
