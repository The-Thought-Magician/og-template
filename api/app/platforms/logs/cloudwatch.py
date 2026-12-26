"""Amazon CloudWatch Logs, through PutLogEvents. The log group and stream must exist."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.aws import sign
from app.platforms.logs import Line, Shipper

PLATFORM = Platform(
    name="Amazon CloudWatch Logs",
    kind="devops",
    docs="https://docs.aws.amazon.com/AmazonCloudWatchLogs/latest/APIReference/API_PutLogEvents.html",
    tested="fake",
)


class Settings(PlatformSettings):
    cloudwatch_region: str
    cloudwatch_log_group: str
    cloudwatch_log_stream: str
    cloudwatch_access_key_id: SecretStr
    cloudwatch_secret_access_key: SecretStr
    cloudwatch_session_token: SecretStr | None = None


@dataclass(frozen=True)
class CloudWatch:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, lines: Sequence[Line]) -> None:
        settings = self.settings
        url = f"https://logs.{settings.cloudwatch_region}.amazonaws.com/"
        # The events of one request must be in order of time.
        events = [
            {"timestamp": int(line.time.timestamp() * 1000), "message": json.dumps(line.document)}
            for line in sorted(lines, key=lambda line: line.time)
        ]
        content = json.dumps(
            {
                "logGroupName": settings.cloudwatch_log_group,
                "logStreamName": settings.cloudwatch_log_stream,
                "logEvents": events,
            }
        ).encode()
        headers = {
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": "Logs_20140328.PutLogEvents",
        }
        session = settings.cloudwatch_session_token
        headers |= sign(
            "POST",
            httpx.URL(url),
            headers,
            content,
            access_key=settings.cloudwatch_access_key_id.get_secret_value(),
            secret_key=settings.cloudwatch_secret_access_key.get_secret_value(),
            region=settings.cloudwatch_region,
            service="logs",
            when=datetime.now(UTC),
            session_token=session.get_secret_value() if session else None,
        )
        request = self.http.build_request("POST", url, content=content, headers=headers)
        response = await call(PLATFORM.name, self.http, request)
        answer = read_answer(PLATFORM.name, response)
        if not isinstance(answer, dict) or "rejectedLogEventsInfo" in answer:
            raise PlatformError(PLATFORM.name, response.status_code, "lines_refused")


def connect(http: httpx.AsyncClient) -> Shipper:
    return CloudWatch(http, Settings.read())
