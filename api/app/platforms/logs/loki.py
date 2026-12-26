"""Grafana Loki, through its push API. The labels are only the service and the level."""

import json
from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, basic, call
from app.platforms.logs import SERVICE, Line, Shipper

PLATFORM = Platform(
    name="Grafana Loki",
    kind="devops",
    docs="https://grafana.com/docs/loki/latest/reference/loki-http-api/#ingest-logs",
    tested="fake",
)


class Settings(PlatformSettings):
    loki_url: str
    loki_username: str | None = None
    loki_password: SecretStr | None = None
    loki_tenant: str | None = None


@dataclass(frozen=True)
class Loki:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, lines: Sequence[Line]) -> None:
        settings = self.settings
        streams: dict[str, list[list[str]]] = {}
        for line in lines:
            document = line.document
            del document["service"], document["level"]
            at = str(int(line.time.timestamp() * 1_000_000) * 1000)
            streams.setdefault(line.level, []).append([at, json.dumps(document)])
        headers: dict[str, str] = {}
        if settings.loki_username and settings.loki_password:
            password = settings.loki_password.get_secret_value()
            headers["Authorization"] = basic(settings.loki_username, password)
        if settings.loki_tenant:
            headers["X-Scope-OrgID"] = settings.loki_tenant
        request = self.http.build_request(
            "POST",
            f"{settings.loki_url.rstrip('/')}/loki/api/v1/push",
            json={
                "streams": [
                    {"stream": {"service": SERVICE, "level": level}, "values": values}
                    for level, values in streams.items()
                ]
            },
            headers=headers,
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Shipper:
    return Loki(http, Settings.read())
