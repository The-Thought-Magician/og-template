"""Elasticsearch. Map `owner` as a keyword field before the first document.

https://www.elastic.co/docs/api/doc/elasticsearch/operation/operation-index
https://www.elastic.co/docs/api/doc/elasticsearch/operation/operation-delete
https://www.elastic.co/docs/api/doc/elasticsearch/operation/operation-search
"""

import httpx
from pydantic import SecretStr, field_validator

from app.platforms import Platform, PlatformSettings, secure_address
from app.platforms.elastic_api import ElasticApi
from app.platforms.search import Search

PLATFORM = Platform(
    name="Elasticsearch",
    kind="backend",
    docs="https://www.elastic.co/docs/api/doc/elasticsearch/operation/operation-index",
    tested="fake",
)


class Settings(PlatformSettings):
    elasticsearch_url: str
    elasticsearch_api_key: SecretStr
    elasticsearch_search_index: str

    @field_validator("elasticsearch_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


def connect(http: httpx.AsyncClient) -> Search:
    settings = Settings.read()
    index = f"{settings.elasticsearch_url}/{settings.elasticsearch_search_index}"
    authorization = f"ApiKey {settings.elasticsearch_api_key.get_secret_value()}"
    return ElasticApi(PLATFORM.name, http, index, authorization)
