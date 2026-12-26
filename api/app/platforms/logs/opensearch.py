"""OpenSearch, into one index through its bulk API."""

from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, basic
from app.platforms.logs import Line, Shipper, bulk

PLATFORM = Platform(
    name="OpenSearch",
    kind="devops",
    docs="https://docs.opensearch.org/latest/api-reference/document-apis/bulk/",
    tested="fake",
)


class Settings(PlatformSettings):
    opensearch_url: str
    opensearch_username: str
    opensearch_password: SecretStr
    opensearch_index: str = "og-template-logs"


@dataclass(frozen=True)
class OpenSearch:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, lines: Sequence[Line]) -> None:
        settings = self.settings
        url = f"{settings.opensearch_url.rstrip('/')}/{settings.opensearch_index}/_bulk"
        password = settings.opensearch_password.get_secret_value()
        headers = {"Authorization": basic(settings.opensearch_username, password)}
        await bulk.send(PLATFORM.name, self.http, url, "index", lines, headers)


def connect(http: httpx.AsyncClient) -> Shipper:
    return OpenSearch(http, Settings.read())
