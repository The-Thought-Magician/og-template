"""Amazon Elastic Container Registry, through ListImages."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer
from app.platforms.aws import sign
from app.platforms.registries import Registry, names

PLATFORM = Platform(
    name="Amazon ECR",
    kind="devops",
    docs="https://docs.aws.amazon.com/AmazonECR/latest/APIReference/API_ListImages.html",
    tested="fake",
)


class Settings(PlatformSettings):
    ecr_region: str
    ecr_access_key_id: SecretStr
    ecr_secret_access_key: SecretStr
    ecr_session_token: SecretStr | None = None


@dataclass(frozen=True)
class Ecr:
    http: httpx.AsyncClient
    settings: Settings

    async def tags(self, repository: str) -> list[str]:
        body = {"repositoryName": repository, "filter": {"tagStatus": "TAGGED"}}
        settings = self.settings
        url = f"https://api.ecr.{settings.ecr_region}.amazonaws.com/"
        content = json.dumps(body).encode()
        headers = {
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": "AmazonEC2ContainerRegistry_V20150921.ListImages",
        }
        session = settings.ecr_session_token
        headers |= sign(
            "POST",
            httpx.URL(url),
            headers,
            content,
            access_key=settings.ecr_access_key_id.get_secret_value(),
            secret_key=settings.ecr_secret_access_key.get_secret_value(),
            region=settings.ecr_region,
            service="ecr",
            when=datetime.now(UTC),
            session_token=session.get_secret_value() if session else None,
        )
        request = self.http.build_request("POST", url, content=content, headers=headers)
        response = await call(PLATFORM.name, self.http, request)
        found = read_answer(PLATFORM.name, response, "imageIds")
        return names(PLATFORM.name, found, "imageTag")


def connect(http: httpx.AsyncClient) -> Registry:
    return Ecr(http, Settings.read())
