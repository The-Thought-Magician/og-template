"""Amazon EventBridge Scheduler, and this project's `python -m app.cloud` with the same API.

SCHEDULER_ENDPOINT chooses a server that is not Amazon's.

https://docs.aws.amazon.com/scheduler/latest/APIReference/API_CreateSchedule.html
https://docs.aws.amazon.com/scheduler/latest/APIReference/API_UpdateSchedule.html
https://docs.aws.amazon.com/scheduler/latest/APIReference/API_DeleteSchedule.html
"""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call
from app.platforms.aws import sign
from app.platforms.schedule import Scheduler, five_fields

PLATFORM = Platform(
    name="Amazon EventBridge Scheduler",
    kind="backend",
    docs="https://docs.aws.amazon.com/scheduler/latest/APIReference/API_CreateSchedule.html",
    tested="fake",
)
# Unix cron counts the week from 0 for Sunday, Amazon from 1, so names are sent.
DAYS = ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")


class Settings(PlatformSettings):
    scheduler_region: str
    scheduler_access_key_id: SecretStr
    scheduler_secret_access_key: SecretStr
    scheduler_queue_arn: str
    scheduler_role_arn: str
    scheduler_group: str = "default"
    scheduler_endpoint: str | None = None


def expression_of(cron: str) -> str:
    minute, hour, day, month, weekday = five_fields(cron)
    if weekday == "*":
        weekday = "?"
    elif day == "*" and "/" not in weekday:
        day, weekday = "?", re.sub("[0-7]", lambda found: DAYS[int(found[0])], weekday)
    else:
        raise ValueError("Amazon takes a day of the month or plain weekdays, not both or steps.")
    return f"cron({minute} {hour} {day} {month} {weekday} *)"


@dataclass(frozen=True)
class EventBridge:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(
        self, method: str, path: str, values: dict[str, object] | None = None
    ) -> httpx.Response:
        settings = self.settings
        endpoint = settings.scheduler_endpoint or (
            f"https://scheduler.{settings.scheduler_region}.amazonaws.com"
        )
        url = httpx.URL(endpoint.rstrip("/") + path)
        content = b"" if values is None else json.dumps(values).encode()
        headers = {} if values is None else {"Content-Type": "application/json"}
        signed = sign(
            method,
            url,
            headers,
            content,
            access_key=settings.scheduler_access_key_id.get_secret_value(),
            secret_key=settings.scheduler_secret_access_key.get_secret_value(),
            region=settings.scheduler_region,
            service="scheduler",
            when=datetime.now(UTC),
        )
        request = self.http.build_request(method, url, content=content, headers=headers | signed)
        return await call(PLATFORM.name, self.http, request)

    async def put(self, name: str, cron: str, timezone: str, body: str) -> None:
        settings = self.settings
        values: dict[str, object] = {
            "GroupName": settings.scheduler_group,
            "ScheduleExpression": expression_of(cron),
            "ScheduleExpressionTimezone": timezone,
            "FlexibleTimeWindow": {"Mode": "OFF"},
            "Target": {
                "Arn": settings.scheduler_queue_arn,
                "RoleArn": settings.scheduler_role_arn,
                "Input": body,
            },
        }
        path = f"/schedules/{quote(name, safe='')}"
        try:
            await self._call("POST", path, values)
        except PlatformError as error:
            if error.http_status != 409:
                raise
            await self._call("PUT", path, values)

    async def delete(self, name: str) -> None:
        group = quote(self.settings.scheduler_group, safe="")
        try:
            await self._call("DELETE", f"/schedules/{quote(name, safe='')}?groupName={group}")
        except PlatformError as error:
            if error.http_status != 404:
                raise


def connect(http: httpx.AsyncClient) -> Scheduler:
    return EventBridge(http, Settings.read())
