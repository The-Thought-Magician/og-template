"""GitLab CI/CD: a new pipeline for a branch."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import (
    Platform,
    PlatformSettings,
    ServerAddress,
    State,
    call,
    read_text,
    state_of,
)
from app.platforms.pipelines import Ci, Run

PLATFORM = Platform(
    name="GitLab CI/CD",
    kind="devops",
    docs="https://docs.gitlab.com/api/pipelines/",
    tested="fake",
)
STATES: dict[str, State] = {
    "created": "pending",
    "waiting_for_resource": "pending",
    "preparing": "pending",
    "waiting_for_callback": "pending",
    "pending": "pending",
    "manual": "pending",
    "scheduled": "pending",
    "running": "running",
    "canceling": "running",
    "success": "success",
    "failed": "failed",
    "canceled": "cancelled",
    "skipped": "cancelled",
}


class Settings(PlatformSettings):
    gitlab_ci_token: SecretStr
    # The project's number, or its path.
    gitlab_ci_project: str
    gitlab_ci_url: ServerAddress = "https://gitlab.com"


@dataclass(frozen=True)
class GitLabCi:
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, branch: str) -> Run:
        return self._read(await self._send("POST", "pipeline", {"ref": branch}))

    async def state(self, id: str) -> Run:
        return self._read(await self._send("GET", f"pipelines/{quote(id, safe='')}"))

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        project = quote(self.settings.gitlab_ci_project, safe="")
        request = self.http.build_request(
            method,
            f"{self.settings.gitlab_ci_url}/api/v4/projects/{project}/{path}",
            json=body,
            headers={"PRIVATE-TOKEN": self.settings.gitlab_ci_token.get_secret_value()},
        )
        return await call(PLATFORM.name, self.http, request)

    def _read(self, response: httpx.Response) -> Run:
        status = read_text(PLATFORM.name, response, "status")
        return Run(read_text(PLATFORM.name, response, "id"), state_of(STATES, status))


def connect(http: httpx.AsyncClient) -> Ci:
    return GitLabCi(http, Settings.read())
