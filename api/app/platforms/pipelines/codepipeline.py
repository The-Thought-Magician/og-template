"""AWS CodePipeline: one run of a pipeline, which builds the pipeline's own source."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from pydantic import SecretStr, field_validator

from app.platforms import Platform, PlatformSettings, State, call, read_text, state_of
from app.platforms.aws import sign
from app.platforms.pipelines import Ci, Run

PLATFORM = Platform(
    name="AWS CodePipeline",
    kind="devops",
    docs=(
        "https://docs.aws.amazon.com/codepipeline/latest/APIReference/"
        "API_StartPipelineExecution.html"
    ),
    tested="fake",
)
# The docs' execution statuses. A status not listed here is "unknown", never a success.
STATES: dict[str, State] = {
    "InProgress": "running",
    "Stopping": "running",
    "Succeeded": "success",
    "Failed": "failed",
    "Stopped": "cancelled",
    "Cancelled": "cancelled",
    "Superseded": "cancelled",
}


REGION = re.compile(r"[a-z]{2}(-[a-z]+)+-\d{1,2}")


class Settings(PlatformSettings):
    codepipeline_region: str
    codepipeline_name: str
    codepipeline_access_key_id: SecretStr
    codepipeline_secret_access_key: SecretStr
    codepipeline_session_token: SecretStr | None = None

    @field_validator("codepipeline_region")
    @classmethod
    def _a_region(cls, value: str) -> str:
        # The region goes into the host name, so only the shape of a region is let through.
        if not REGION.fullmatch(value):
            raise ValueError("The CodePipeline region must look like eu-west-1.")
        return value


@dataclass(frozen=True)
class CodePipeline:
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, branch: str) -> Run:
        # StartPipelineExecution builds the latest commit of the pipeline's own source, so the
        # branch argument is not sent.
        _ = branch
        response = await self._send("StartPipelineExecution", {"name": self._name()})
        run_id = read_text(PLATFORM.name, response, "pipelineExecutionId")
        return Run(run_id, "running")

    async def state(self, id: str) -> Run:
        body = {"pipelineName": self._name(), "pipelineExecutionId": id}
        response = await self._send("GetPipelineExecution", body)
        status = read_text(PLATFORM.name, response, "pipelineExecution", "status")
        return Run(id, state_of(STATES, status))

    def _name(self) -> str:
        return self.settings.codepipeline_name

    async def _send(self, action: str, body: Mapping[str, object]) -> httpx.Response:
        settings = self.settings
        url = f"https://codepipeline.{settings.codepipeline_region}.amazonaws.com/"
        content = json.dumps(body).encode()
        headers = {
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": f"CodePipeline_20150709.{action}",
        }
        session = settings.codepipeline_session_token
        headers |= sign(
            "POST",
            httpx.URL(url),
            headers,
            content,
            access_key=settings.codepipeline_access_key_id.get_secret_value(),
            secret_key=settings.codepipeline_secret_access_key.get_secret_value(),
            region=settings.codepipeline_region,
            service="codepipeline",
            when=datetime.now(UTC),
            session_token=session.get_secret_value() if session else None,
        )
        request = self.http.build_request("POST", url, content=content, headers=headers)
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Ci:
    return CodePipeline(http, Settings.read())
