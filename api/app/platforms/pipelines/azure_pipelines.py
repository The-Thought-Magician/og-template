"""Azure Pipelines: a run of one pipeline for a branch, with a personal access token."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, State, basic, call, read_text, state_of
from app.platforms.pipelines import Ci, Run

PLATFORM = Platform(
    name="Azure Pipelines",
    kind="devops",
    docs="https://learn.microsoft.com/en-us/rest/api/azure/devops/pipelines/runs/run-pipeline",
    tested="fake",
)
STATES: dict[str, State] = {
    "inProgress": "running",
    "canceling": "running",
    "succeeded": "success",
    "failed": "failed",
    "canceled": "cancelled",
}


class Settings(PlatformSettings):
    azure_pipelines_token: SecretStr
    azure_pipelines_organization: str
    azure_pipelines_project: str
    azure_pipelines_id: int


@dataclass(frozen=True)
class AzurePipelines:
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, branch: str) -> Run:
        repository = {"refName": f"refs/heads/{branch}"}
        body = {"resources": {"repositories": {"self": repository}}}
        return self._read(await self._send("POST", "runs", body))

    async def state(self, id: str) -> Run:
        return self._read(await self._send("GET", f"runs/{quote(id, safe='')}"))

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        settings = self.settings
        url = (
            f"https://dev.azure.com/{settings.azure_pipelines_organization}"
            f"/{quote(settings.azure_pipelines_project, safe='')}/_apis/pipelines"
            f"/{settings.azure_pipelines_id}/{path}?api-version=7.1"
        )
        headers = {"Authorization": basic("", settings.azure_pipelines_token.get_secret_value())}
        request = self.http.build_request(method, url, json=body, headers=headers)
        return await call(PLATFORM.name, self.http, request)

    def _read(self, response: httpx.Response) -> Run:
        status = read_text(PLATFORM.name, response, "state")
        # A finished run says how it went in its result.
        if status == "completed":
            status = read_text(PLATFORM.name, response, "result")
        return Run(read_text(PLATFORM.name, response, "id"), state_of(STATES, status))


def connect(http: httpx.AsyncClient) -> Ci:
    return AzurePipelines(http, Settings.read())
