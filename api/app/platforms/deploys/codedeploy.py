"""AWS CodeDeploy, deploying a commit of a GitHub repository to one deployment group."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import ClassVar, Literal

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, State, call, read_text, state_of
from app.platforms.aws import sign
from app.platforms.deploys import Deployer, Deployment

PLATFORM = Platform(
    name="AWS CodeDeploy",
    kind="devops",
    docs="https://docs.aws.amazon.com/codedeploy/latest/APIReference/API_CreateDeployment.html",
    tested="fake",
)
STATES: dict[str, State] = {
    "Created": "pending",
    "Queued": "pending",
    "Ready": "running",
    "InProgress": "running",
    "Baking": "running",
    "Succeeded": "success",
    "Failed": "failed",
    "Stopped": "cancelled",
}


class Settings(PlatformSettings):
    codedeploy_region: str
    codedeploy_application: str
    codedeploy_group: str
    # As CodeDeploy knows it: owner/name.
    codedeploy_repository: str
    codedeploy_access_key_id: SecretStr
    codedeploy_secret_access_key: SecretStr
    codedeploy_session_token: SecretStr | None = None


@dataclass(frozen=True)
class CodeDeploy:
    takes: ClassVar[Literal["commit", "image"]] = "commit"
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, ref: str) -> Deployment:
        location = {"repository": self.settings.codedeploy_repository, "commitId": ref}
        response = await self._send(
            "CreateDeployment",
            {
                "applicationName": self.settings.codedeploy_application,
                "deploymentGroupName": self.settings.codedeploy_group,
                "revision": {"revisionType": "GitHub", "gitHubLocation": location},
            },
        )
        return Deployment(read_text(PLATFORM.name, response, "deploymentId"), "pending")

    async def state(self, id: str) -> Deployment:
        response = await self._send("GetDeployment", {"deploymentId": id})
        found = read_text(PLATFORM.name, response, "deploymentInfo", "status")
        return Deployment(id, state_of(STATES, found))

    async def _send(self, action: str, body: dict[str, object]) -> httpx.Response:
        settings = self.settings
        url = f"https://codedeploy.{settings.codedeploy_region}.amazonaws.com/"
        content = json.dumps(body).encode()
        headers = {
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": f"CodeDeploy_20141006.{action}",
        }
        session = settings.codedeploy_session_token
        headers |= sign(
            "POST",
            httpx.URL(url),
            headers,
            content,
            access_key=settings.codedeploy_access_key_id.get_secret_value(),
            secret_key=settings.codedeploy_secret_access_key.get_secret_value(),
            region=settings.codedeploy_region,
            service="codedeploy",
            when=datetime.now(UTC),
            session_token=session.get_secret_value() if session else None,
        )
        request = self.http.build_request("POST", url, content=content, headers=headers)
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Deployer:
    return CodeDeploy(http, Settings.read())
