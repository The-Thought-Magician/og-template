"""GitHub Actions: running one workflow by hand. The workflow must allow workflow_dispatch."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, State, call, read_text, state_of
from app.platforms.pipelines import Ci, Run

PLATFORM = Platform(
    name="GitHub Actions",
    kind="devops",
    docs="https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event",
    tested="fake",
)
STATES: dict[str, State] = {
    "queued": "pending",
    "requested": "pending",
    "waiting": "pending",
    "pending": "pending",
    "in_progress": "running",
    "success": "success",
    "failure": "failed",
    "timed_out": "failed",
    "startup_failure": "failed",
    "cancelled": "cancelled",
}


class Settings(PlatformSettings):
    github_actions_token: SecretStr
    # owner/name
    github_actions_repository: str
    # Such as ci.yml.
    github_actions_workflow: str


@dataclass(frozen=True)
class GitHubActions:
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, branch: str) -> Run:
        workflow = quote(self.settings.github_actions_workflow, safe="")
        body = {"ref": branch, "return_run_details": True}
        response = await self._send("POST", f"workflows/{workflow}/dispatches", body)
        return Run(read_text(PLATFORM.name, response, "workflow_run_id"), "pending")

    async def state(self, id: str) -> Run:
        response = await self._send("GET", f"runs/{quote(id, safe='')}")
        status = read_text(PLATFORM.name, response, "status")
        # A finished run says how it went in its conclusion.
        if status == "completed":
            status = read_text(PLATFORM.name, response, "conclusion")
        return Run(id, state_of(STATES, status))

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"https://api.github.com/repos/{self.settings.github_actions_repository}/actions/{path}",
            json=body,
            headers={
                "Authorization": f"Bearer {self.settings.github_actions_token.get_secret_value()}"
            },
        )
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Ci:
    return GitHubActions(http, Settings.read())
