"""Railway, through its GraphQL API: a commit of the repository linked to one service."""

from dataclasses import dataclass
from typing import ClassVar, Literal

import httpx
from pydantic import SecretStr

from app.platforms import (
    Platform,
    PlatformError,
    PlatformSettings,
    State,
    call,
    read_answer,
    read_text,
    state_of,
)
from app.platforms.deploys import Deployer, Deployment

PLATFORM = Platform(
    name="Railway",
    kind="devops",
    docs="https://docs.railway.com/integrations/api/manage-services",
    tested="fake",
)
STATES: dict[str, State] = {
    "WAITING": "pending",
    "QUEUED": "pending",
    "BUILDING": "running",
    "DEPLOYING": "running",
    "SUCCESS": "success",
    "SLEEPING": "success",
    "FAILED": "failed",
    "CRASHED": "failed",
    "SKIPPED": "cancelled",
    "REMOVED": "cancelled",
}
DEPLOY = (
    "mutation serviceInstanceDeployV2($serviceId: String!, $environmentId: String!, "
    "$commitSha: String!) { serviceInstanceDeployV2(serviceId: $serviceId, "
    "environmentId: $environmentId, commitSha: $commitSha) }"
)
STATE = "query deployment($id: String!) { deployment(id: $id) { id status } }"
ROLLBACK = "mutation deploymentRollback($id: String!) { deploymentRollback(id: $id) { id status } }"


class Settings(PlatformSettings):
    railway_token: SecretStr
    railway_service_id: str
    railway_environment_id: str


@dataclass(frozen=True)
class Railway:
    takes: ClassVar[Literal["commit", "image"]] = "commit"
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, ref: str) -> Deployment:
        variables = {
            "serviceId": self.settings.railway_service_id,
            "environmentId": self.settings.railway_environment_id,
            "commitSha": ref,
        }
        response = await self._send(DEPLOY, variables)
        found = read_text(PLATFORM.name, response, "data", "serviceInstanceDeployV2")
        return Deployment(found, "pending")

    async def state(self, id: str) -> Deployment:
        response = await self._send(STATE, {"id": id})
        status = read_text(PLATFORM.name, response, "data", "deployment", "status")
        return Deployment(id, state_of(STATES, status))

    async def rollback(self, id: str) -> Deployment:
        response = await self._send(ROLLBACK, {"id": id})
        status = read_text(PLATFORM.name, response, "data", "deploymentRollback", "status")
        return Deployment(id, state_of(STATES, status))

    async def _send(self, query: str, variables: dict[str, str]) -> httpx.Response:
        token = self.settings.railway_token.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://backboard.railway.com/graphql/v2",
            json={"query": query, "variables": variables},
            headers={"Authorization": f"Bearer {token}"},
        )
        response = await call(PLATFORM.name, self.http, request)
        answer = read_answer(PLATFORM.name, response)
        # GraphQL refuses inside a successful answer.
        if not isinstance(answer, dict) or "errors" in answer:
            raise PlatformError(PLATFORM.name, response.status_code, "refused")
        return response


def connect(http: httpx.AsyncClient) -> Deployer:
    return Railway(http, Settings.read())
