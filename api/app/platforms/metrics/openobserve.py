"""OpenObserve, through its JSON metrics intake."""

from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import (
    Platform,
    PlatformError,
    PlatformSettings,
    ServerAddress,
    basic,
    call,
    read_answer,
)
from app.platforms.metrics import Meter, Point, milliseconds

PLATFORM = Platform(
    name="OpenObserve",
    kind="devops",
    docs="https://openobserve.ai/docs/api/ingestion/metrics/json/",
    tested="fake",
)


class Settings(PlatformSettings):
    openobserve_url: ServerAddress
    openobserve_organization: str = "default"
    openobserve_user: str
    openobserve_password: SecretStr


@dataclass(frozen=True)
class OpenObserve:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, points: Sequence[Point]) -> None:
        settings = self.settings
        records = [
            point.labels
            | {
                "__name__": point.name,
                "__type__": point.kind,
                "_timestamp": milliseconds(point.time),
                "value": point.value,
            }
            for point in points
        ]
        password = settings.openobserve_password.get_secret_value()
        organization = quote(settings.openobserve_organization, safe="")
        request = self.http.build_request(
            "POST",
            f"{settings.openobserve_url}/api/{organization}/ingest/metrics/_json",
            json=records,
            headers={"Authorization": basic(settings.openobserve_user, password)},
        )
        response = await call(PLATFORM.name, self.http, request)
        # Refused records are counted in an answer with status 200.
        streams = read_answer(PLATFORM.name, response, "status")
        if not isinstance(streams, list) or any(
            read_answer(PLATFORM.name, response, "status", number, "failed")
            for number in range(len(streams))
        ):
            raise PlatformError(PLATFORM.name, response.status_code, "refused")


def connect(http: httpx.AsyncClient) -> Meter:
    return OpenObserve(http, Settings.read())
