"""Google Cloud Logging, through entries.write, signed in with a service account."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from app.platforms import Platform, call, gcp
from app.platforms.logs import SERVICE, Line, Shipper
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Google Cloud Logging",
    kind="devops",
    docs="https://cloud.google.com/logging/docs/reference/v2/rest/v2/entries/write",
    tested="fake",
)
SCOPE = "https://www.googleapis.com/auth/logging.write"


class Settings(gcp.Settings):
    google_logging_project: str


@dataclass(frozen=True)
class GoogleLogging:
    http: httpx.AsyncClient
    tokens: Tokens
    project: str

    async def send(self, lines: Sequence[Line]) -> None:
        entries = []
        for line in lines:
            document = line.document
            level = document.pop("level")
            del document["service"]
            entries.append(
                {
                    "timestamp": line.time.isoformat(),
                    "severity": level.upper(),
                    "jsonPayload": document,
                }
            )
        token = await self.tokens.get(datetime.now(UTC))
        request = self.http.build_request(
            "POST",
            "https://logging.googleapis.com/v2/entries:write",
            json={
                "logName": f"projects/{self.project}/logs/{SERVICE}",
                "resource": {"type": "global"},
                "entries": entries,
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Shipper:
    settings = Settings.read()
    return GoogleLogging(http, gcp.tokens(http, settings, SCOPE), settings.google_logging_project)
