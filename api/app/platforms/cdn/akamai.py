"""Akamai's fast purge: removes the cached copies of full addresses, signed with EdgeGrid.

https://techdocs.akamai.com/purge-cache/reference/post-invalidate-url
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import httpx
from pydantic import SecretStr, field_validator

from app.platforms import Platform, PlatformError, PlatformSettings, call, edgegrid, read_text
from app.platforms.cdn import Purger

PLATFORM = Platform(
    name="Akamai fast purge",
    kind="devops",
    docs="https://techdocs.akamai.com/purge-cache/reference/post-invalidate-url",
    tested="fake",
)
# A host name from the credentials file, such as akab-xxxx.luna.akamaiapis.net.
HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}[A-Za-z0-9]")


class Settings(PlatformSettings):
    akamai_host: str
    akamai_client_token: SecretStr
    akamai_client_secret: SecretStr
    akamai_access_token: SecretStr
    # Staging is a separate network with its own purge limits.
    akamai_network: Literal["staging", "production"] = "production"

    @field_validator("akamai_host")
    @classmethod
    def _a_host_name(cls, value: str) -> str:
        # The value is not repeated: it can show a part of the credentials.
        if not HOST.fullmatch(value):
            raise ValueError("The Akamai host must be a host name, without https or a path.")
        return value


@dataclass(frozen=True)
class AkamaiPurge:
    http: httpx.AsyncClient
    settings: Settings

    async def purge(self, urls: Sequence[str]) -> None:
        if not urls:
            # Nothing to remove: an empty list is not sent, as the docs give no reason for it.
            return
        payload = json.dumps({"objects": list(urls)}).encode()
        request = self.http.build_request(
            "POST",
            f"https://{self.settings.akamai_host}/ccu/v3/invalidate/url/"
            f"{self.settings.akamai_network}",
            content=payload,
            headers={"Content-Type": "application/json"},
        )
        request.headers["Authorization"] = edgegrid.header(
            request,
            client_token=self.settings.akamai_client_token.get_secret_value(),
            client_secret=self.settings.akamai_client_secret.get_secret_value(),
            access_token=self.settings.akamai_access_token.get_secret_value(),
            when=edgegrid.timestamp(datetime.now(UTC)),
            nonce=edgegrid.new_nonce(),
        )
        response = await call(PLATFORM.name, self.http, request)
        # The docs give 201 for an accepted purge; another success status is not that answer.
        if response.status_code != 201:
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        read_text(PLATFORM.name, response, "supportId")


def connect(http: httpx.AsyncClient) -> Purger:
    return AkamaiPurge(http, Settings.read())
