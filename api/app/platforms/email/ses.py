"""Amazon SES, API v2 SendEmail. Docs: https://docs.aws.amazon.com/ses/latest/APIReference-V2/API_SendEmail.html"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.platforms import Platform, call, read_settings
from app.platforms.aws import sign
from app.platforms.email import Email, Sender

PLATFORM = Platform(
    name="Amazon SES",
    kind="backend",
    docs="https://docs.aws.amazon.com/ses/latest/APIReference-V2/API_SendEmail.html",
    tested="fake",
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    aws_access_key_id: SecretStr
    aws_secret_access_key: SecretStr
    aws_region: str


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
        )
        request = self.http.build_request("POST", url, content=body, headers=headers)
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Sender:
    return Ses(http, read_settings(Settings))
