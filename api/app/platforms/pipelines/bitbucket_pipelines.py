"""Bitbucket Pipelines: the branch's pipeline, with an access token of the repository."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, State, call, read_text, state_of
from app.platforms.pipelines import Ci, Run

PLATFORM = Platform(
    name="Bitbucket Pipelines",
    kind="devops",
    docs="https://developer.atlassian.com/cloud/bitbucket/rest/api-group-pipelines/",
    tested="fake",
)
STATES: dict[str, State] = {
    "PENDING": "pending",
    "IN_PROGRESS": "running",
    "SUCCESSFUL": "success",
    "FAILED": "failed",
    "ERROR": "failed",
    "STOPPED": "cancelled",
}


class Settings(PlatformSettings):
    bitbucket_pipelines_token: SecretStr
    bitbucket_pipelines_workspace: str
    bitbucket_pipelines_repository: str


@dataclass(frozen=True)
class BitbucketPipelines:
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, branch: str) -> Run:
        target = {"type": "pipeline_ref_target", "ref_type": "branch", "ref_name": branch}
        return self._read(await self._send("POST", "", {"target": target}))

    async def state(self, id: str) -> Run:
        return self._read(await self._send("GET", f"/{quote(id, safe='')}"))

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        settings = self.settings
        token = settings.bitbucket_pipelines_token.get_secret_value()
        request = self.http.build_request(
            method,
            f"https://api.bitbucket.org/2.0/repositories/{settings.bitbucket_pipelines_workspace}"
            f"/{settings.bitbucket_pipelines_repository}/pipelines{path}",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        return await call(PLATFORM.name, self.http, request)

    def _read(self, response: httpx.Response) -> Run:
        status = read_text(PLATFORM.name, response, "state", "name")
        # A finished pipeline says how it went in its result.
        if status == "COMPLETED":
            status = read_text(PLATFORM.name, response, "state", "result", "name")
        return Run(read_text(PLATFORM.name, response, "uuid"), state_of(STATES, status))


def connect(http: httpx.AsyncClient) -> Ci:
    return BitbucketPipelines(http, Settings.read())
