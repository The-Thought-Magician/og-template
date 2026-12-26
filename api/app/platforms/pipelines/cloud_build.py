"""Google Cloud Build: running one trigger for a branch."""

from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote

import httpx

from app.platforms import Platform, State, call, gcp, read_text, state_of
from app.platforms.pipelines import Ci, Run
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Google Cloud Build",
    kind="devops",
    docs="https://cloudbuild.googleapis.com/$discovery/rest?version=v1",
    tested="fake",
)
STATES: dict[str, State] = {
    "PENDING": "pending",
    "QUEUED": "pending",
    "WORKING": "running",
    "SUCCESS": "success",
    "FAILURE": "failed",
    "INTERNAL_ERROR": "failed",
    "TIMEOUT": "failed",
    "EXPIRED": "failed",
    "CANCELLED": "cancelled",
}
SCOPE = "https://www.googleapis.com/auth/cloud-platform"


class Settings(gcp.Settings):
    cloud_build_project: str
    cloud_build_trigger: str


@dataclass(frozen=True)
class CloudBuild:
    http: httpx.AsyncClient
    settings: Settings
    tokens: Tokens

    async def start(self, branch: str) -> Run:
        trigger = quote(self.settings.cloud_build_trigger, safe="")
        response = await self._send("POST", f"triggers/{trigger}:run", {"branchName": branch})
        found = read_text(PLATFORM.name, response, "metadata", "build", "id")
        return Run(found, "pending")

    async def state(self, id: str) -> Run:
        response = await self._send("GET", f"builds/{quote(id, safe='')}")
        status = read_text(PLATFORM.name, response, "status")
        return Run(id, state_of(STATES, status))

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        project = self.settings.cloud_build_project
        token = await self.tokens.get(datetime.now(UTC))
        request = self.http.build_request(
            method,
            f"https://cloudbuild.googleapis.com/v1/projects/{project}/{path}",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Ci:
    settings = Settings.read()
    return CloudBuild(http, settings, gcp.tokens(http, settings, SCOPE))
