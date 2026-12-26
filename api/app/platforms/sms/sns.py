"""Amazon SNS SMS, sent through the Publish call with a PhoneNumber, signed with SigV4.

Source: https://docs.aws.amazon.com/sns/latest/api/API_Publish.html (the Query request with
Action=Publish, PhoneNumber, Message and Version=2010-03-31, and the Signature Version 4 rule).
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlencode

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.aws import sign
from app.platforms.sms import Sms, Texter

PLATFORM = Platform(
    name="Amazon SNS",
    kind="backend",
    docs="https://docs.aws.amazon.com/sns/latest/api/API_Publish.html",
    tested="fake",
)


class Settings(PlatformSettings):
    aws_access_key_id: SecretStr
    aws_secret_access_key: SecretStr
    aws_region: str


@dataclass(frozen=True)
class Sns:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, sms: Sms) -> None:
        query = urlencode(
            {
                "Action": "Publish",
                "PhoneNumber": sms.to,
                "Message": sms.text,
                "Version": "2010-03-31",
            }
        )
        region = self.settings.aws_region
        url = httpx.URL(f"https://sns.{region}.amazonaws.com/?{query}")
        headers = sign(
            "GET",
            url,
            {},
            b"",
            access_key=self.settings.aws_access_key_id.get_secret_value(),
            secret_key=self.settings.aws_secret_access_key.get_secret_value(),
            region=region,
            service="sns",
            when=datetime.now(UTC),
        )
        request = self.http.build_request("GET", url, headers=headers)
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Texter:
    return Sns(http, Settings.read())
