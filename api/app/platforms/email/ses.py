"""Amazon SES, sent through the API v2 SendEmail call and signed with SigV4."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.aws import sign
from app.platforms.email import Email, Sender

PLATFORM = Platform(
    name="Amazon SES",
    kind="backend",
    docs="https://docs.aws.amazon.com/ses/latest/APIReference-V2/API_SendEmail.html",
    tested="fake",
)


class Settings(PlatformSettings):
    aws_access_key_id: SecretStr
    aws_secret_access_key: SecretStr
    aws_region: str
    # Only temporary credentials have one.
    aws_session_token: SecretStr | None = None


@dataclass(frozen=True)
class Ses:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, email: Email) -> None:
        body = json.dumps(
            {
                "FromEmailAddress": email.sender,
                "Destination": {"ToAddresses": [email.to]},
                "Content": {
                    "Simple": {
                        "Subject": {"Data": email.subject, "Charset": "UTF-8"},
                        "Body": {"Text": {"Data": email.text, "Charset": "UTF-8"}},
                    }
                },
            }
        ).encode()
        url = httpx.URL(
            f"https://email.{self.settings.aws_region}.amazonaws.com/v2/email/outbound-emails"
        )
        headers = {"Content-Type": "application/json"}
        token = self.settings.aws_session_token
        headers |= sign(
            "POST",
            url,
            headers,
            body,
            access_key=self.settings.aws_access_key_id.get_secret_value(),
            secret_key=self.settings.aws_secret_access_key.get_secret_value(),
            region=self.settings.aws_region,
            service="ses",
            when=datetime.now(UTC),
            session_token=token.get_secret_value() if token else None,
        )
        request = self.http.build_request("POST", url, content=body, headers=headers)
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Sender:
    return Ses(http, Settings.read())
