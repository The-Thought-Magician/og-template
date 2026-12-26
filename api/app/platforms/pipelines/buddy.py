"""Buddy: an execution of one pipeline for a branch."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, State, call, read_text, state_of
from app.platforms.pipelines import Ci, Run

PLATFORM = Platform(
    name="Buddy",
    kind="devops",
    docs="https://buddy.works/docs/api/pipelines/executions/run",
    tested="fake",
)
STATES: dict[str, State] = {
    "INITIAL": "pending",
    "ENQUEUED": "pending",
    "INPROGRESS": "running",
    "SUCCESSFUL": "success",
    "FAILED": "failed",
    "TERMINATED": "cancelled",
}


class Settings(PlatformSettings):
    buddy_token: SecretStr
    buddy_workspace: str
    buddy_project: str
    buddy_pipeline_id: int


@dataclass(frozen=True)
class Buddy:
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, branch: str) -> Run:
        return self._read(await self._send("POST", "", {"branch": {"name": branch}}))

    async def state(self, id: str) -> Run:
        return self._read(await self._send("GET", f"/{quote(id, safe='')}"))

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        settings = self.settings
        request = self.http.build_request(
            method,
            f"https://api.buddy.works/workspaces/{settings.buddy_workspace}"
            f"/projects/{settings.buddy_project}/pipelines/{settings.buddy_pipeline_id}"
            f"/executions{path}",
            json=body,
            headers={"Authorization": f"Bearer {settings.buddy_token.get_secret_value()}"},
        )
        return await call(PLATFORM.name, self.http, request)

    def _read(self, response: httpx.Response) -> Run:
        status = read_text(PLATFORM.name, response, "status")
        return Run(read_text(PLATFORM.name, response, "id"), state_of(STATES, status))


def connect(http: httpx.AsyncClient) -> Ci:
    return Buddy(http, Settings.read())
