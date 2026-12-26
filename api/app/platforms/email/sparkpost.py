"""SparkPost, sent through its transmissions call, in the US or the EU."""

from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.email import Email, Sender

PLATFORM = Platform(
    name="SparkPost",
    kind="backend",
    docs="https://developers.sparkpost.com/api/transmissions/",
    tested="fake",
)
HOSTS = {"us": "https://api.sparkpost.com", "eu": "https://api.eu.sparkpost.com"}


class Settings(PlatformSettings):
    sparkpost_api_key: SecretStr
    sparkpost_region: Literal["us", "eu"] = "us"


@dataclass(frozen=True)
class SparkPost:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, email: Email) -> None:
        host = HOSTS[self.settings.sparkpost_region]
        request = self.http.build_request(
            "POST",
            f"{host}/api/v1/transmissions",
            json={
                "recipients": [{"address": {"email": email.to}}],
                "content": {
                    "from": email.sender,
                    "subject": email.subject,
                    "text": email.text,
                },
            },
            headers={"Authorization": self.settings.sparkpost_api_key.get_secret_value()},
        )
        response = await call(PLATFORM.name, self.http, request)
        # SparkPost answers 200 even when it accepted no recipient, so the count decides.
        if read_answer(PLATFORM.name, response, "results", "total_accepted_recipients") == 0:
            raise PlatformError(PLATFORM.name, response.status_code, "no_recipient")


def connect(http: httpx.AsyncClient) -> Sender:
    return SparkPost(http, Settings.read())
