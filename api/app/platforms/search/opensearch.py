"""OpenSearch. Map `owner` as a keyword field before the first document.

https://docs.opensearch.org/latest/api-reference/document-apis/index-document/
https://docs.opensearch.org/latest/api-reference/document-apis/delete-document/
https://docs.opensearch.org/latest/api-reference/search-apis/search/
https://docs.opensearch.org/latest/getting-started/communicate/
"""

import httpx
from pydantic import SecretStr, field_validator

from app.platforms import Platform, PlatformSettings, basic, secure_address
from app.platforms.elastic_api import ElasticApi
from app.platforms.search import Search

PLATFORM = Platform(
    name="OpenSearch",
    kind="backend",
    docs="https://docs.opensearch.org/latest/api-reference/document-apis/index-document/",
    tested="fake",
)


class Settings(PlatformSettings):
    opensearch_url: str
    opensearch_username: str
    opensearch_password: SecretStr
    opensearch_search_index: str

    @field_validator("opensearch_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


def connect(http: httpx.AsyncClient) -> Search:
    settings = Settings.read()
    index = f"{settings.opensearch_url}/{settings.opensearch_search_index}"
    authorization = basic(
        settings.opensearch_username, settings.opensearch_password.get_secret_value()
    )
    return ElasticApi(PLATFORM.name, http, index, authorization)
