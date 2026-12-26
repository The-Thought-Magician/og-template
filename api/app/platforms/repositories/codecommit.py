"""AWS CodeCommit, through GetBranch."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_text
from app.platforms.aws import sign
from app.platforms.repositories import Repository

PLATFORM = Platform(
    name="AWS CodeCommit",
    kind="devops",
    docs="https://docs.aws.amazon.com/codecommit/latest/APIReference/API_GetBranch.html",
    tested="fake",
)


class Settings(PlatformSettings):
    codecommit_region: str
    codecommit_access_key_id: SecretStr
    codecommit_secret_access_key: SecretStr
    codecommit_session_token: SecretStr | None = None
    codecommit_repository: str


@dataclass(frozen=True)
class CodeCommit:
    http: httpx.AsyncClient
    settings: Settings

    async def latest_commit(self, branch: str) -> str:
        body = {"repositoryName": self.settings.codecommit_repository, "branchName": branch}
        settings = self.settings
        url = f"https://codecommit.{settings.codecommit_region}.amazonaws.com/"
        content = json.dumps(body).encode()
        headers = {
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": "CodeCommit_20150413.GetBranch",
        }
        session = settings.codecommit_session_token
        headers |= sign(
            "POST",
            httpx.URL(url),
            headers,
            content,
            access_key=settings.codecommit_access_key_id.get_secret_value(),
            secret_key=settings.codecommit_secret_access_key.get_secret_value(),
            region=settings.codecommit_region,
            service="codecommit",
            when=datetime.now(UTC),
            session_token=session.get_secret_value() if session else None,
        )
        request = self.http.build_request("POST", url, content=content, headers=headers)
        response = await call(PLATFORM.name, self.http, request)
        return read_text(PLATFORM.name, response, "branch", "commitId")


def connect(http: httpx.AsyncClient) -> Repository:
    return CodeCommit(http, Settings.read())
