"""Elasticsearch, into a data stream through its bulk API."""

from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.logs import Line, Shipper, bulk

PLATFORM = Platform(
    name="Elasticsearch",
    kind="devops",
    docs="https://www.elastic.co/docs/api/doc/elasticsearch/operation/operation-bulk",
    tested="fake",
)


class Settings(PlatformSettings):
    elasticsearch_url: str
    elasticsearch_api_key: SecretStr
    elasticsearch_index: str = "logs-ogtemplate-default"


@dataclass(frozen=True)
class Elasticsearch:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, lines: Sequence[Line]) -> None:
        settings = self.settings
        url = f"{settings.elasticsearch_url.rstrip('/')}/{settings.elasticsearch_index}/_bulk"
        key = settings.elasticsearch_api_key.get_secret_value()
        headers = {"Authorization": f"ApiKey {key}"}
        # A data stream takes only the create action.
        await bulk.send(PLATFORM.name, self.http, url, "create", lines, headers)


def connect(http: httpx.AsyncClient) -> Shipper:
    return Elasticsearch(http, Settings.read())
