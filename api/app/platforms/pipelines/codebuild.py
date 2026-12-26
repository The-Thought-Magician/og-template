"""AWS CodeBuild: a build of one project at a branch's latest commit."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, State, call, read_text, state_of
from app.platforms.aws import sign
from app.platforms.pipelines import Ci, Run

PLATFORM = Platform(
    name="AWS CodeBuild",
    kind="devops",
    docs="https://docs.aws.amazon.com/codebuild/latest/APIReference/API_StartBuild.html",
    tested="fake",
)
STATES: dict[str, State] = {
    "IN_PROGRESS": "running",
    "SUCCEEDED": "success",
    "FAILED": "failed",
    "FAULT": "failed",
    "TIMED_OUT": "failed",
    "STOPPED": "cancelled",
}


class Settings(PlatformSettings):
    codebuild_region: str
    codebuild_project: str
    codebuild_access_key_id: SecretStr
    codebuild_secret_access_key: SecretStr
    codebuild_session_token: SecretStr | None = None


@dataclass(frozen=True)
class CodeBuild:
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, branch: str) -> Run:
        body = {"projectName": self.settings.codebuild_project, "sourceVersion": branch}
        response = await self._send("StartBuild", body)
        status = read_text(PLATFORM.name, response, "build", "buildStatus")
        return Run(read_text(PLATFORM.name, response, "build", "id"), state_of(STATES, status))

    async def state(self, id: str) -> Run:
        response = await self._send("BatchGetBuilds", {"ids": [id]})
        status = read_text(PLATFORM.name, response, "builds", 0, "buildStatus")
        return Run(id, state_of(STATES, status))

    async def _send(self, action: str, body: Mapping[str, object]) -> httpx.Response:
        settings = self.settings
        url = f"https://codebuild.{settings.codebuild_region}.amazonaws.com/"
        content = json.dumps(body).encode()
        headers = {
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": f"CodeBuild_20161006.{action}",
        }
        session = settings.codebuild_session_token
        headers |= sign(
            "POST",
            httpx.URL(url),
            headers,
            content,
            access_key=settings.codebuild_access_key_id.get_secret_value(),
            secret_key=settings.codebuild_secret_access_key.get_secret_value(),
            region=settings.codebuild_region,
            service="codebuild",
            when=datetime.now(UTC),
            session_token=session.get_secret_value() if session else None,
        )
        request = self.http.build_request("POST", url, content=content, headers=headers)
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Ci:
    return CodeBuild(http, Settings.read())
