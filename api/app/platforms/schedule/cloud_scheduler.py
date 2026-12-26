"""Google Cloud Scheduler, publishing to the Pub/Sub topic the job queue reads.

https://docs.cloud.google.com/scheduler/docs/reference/rest/v1/projects.locations.jobs
"""

import base64
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote

import httpx

from app.platforms import Platform, PlatformError, call, gcp
from app.platforms.schedule import Scheduler, five_fields
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Google Cloud Scheduler",
    kind="backend",
    docs="https://docs.cloud.google.com/scheduler/docs/reference/rest/v1/projects.locations.jobs/create",
    tested="fake",
)
SCOPE = "https://www.googleapis.com/auth/cloud-platform"


class Settings(gcp.Settings):
    cloud_scheduler_location: str
    pubsub_topic: str


@dataclass(frozen=True)
class CloudScheduler:
    http: httpx.AsyncClient
    settings: Settings
    tokens: Tokens

    async def _call(
        self, method: str, path: str, job: dict[str, object] | None = None
    ) -> httpx.Response:
        token = await self.tokens.get(datetime.now(UTC))
        request = self.http.build_request(
            method,
            f"https://cloudscheduler.googleapis.com/v1/{path}",
            json=job,
            headers={"Authorization": f"Bearer {token}"},
        )
        return await call(PLATFORM.name, self.http, request)

    def _job(self, name: str) -> str:
        return f"{self.settings.cloud_scheduler_location}/jobs/{quote(name, safe='')}"

    async def put(self, name: str, cron: str, timezone: str, body: str) -> None:
        job: dict[str, object] = {
            "name": self._job(name),
            "schedule": " ".join(five_fields(cron)),
            "timeZone": timezone,
            "pubsubTarget": {
                "topicName": self.settings.pubsub_topic,
                "data": base64.b64encode(body.encode()).decode(),
            },
        }
        try:
            await self._call("POST", f"{self.settings.cloud_scheduler_location}/jobs", job)
        except PlatformError as error:
            if error.http_status != 409:
                raise
            changed = "updateMask=schedule%2CtimeZone%2CpubsubTarget"
            await self._call("PATCH", f"{self._job(name)}?{changed}", job)

    async def delete(self, name: str) -> None:
        try:
            await self._call("DELETE", self._job(name))
        except PlatformError as error:
            if error.http_status != 404:
                raise


def connect(http: httpx.AsyncClient) -> Scheduler:
    settings = Settings.read()
    return CloudScheduler(http, settings, gcp.tokens(http, settings, SCOPE))
