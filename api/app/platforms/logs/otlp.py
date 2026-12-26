"""OpenTelemetry logs over OTLP/HTTP with JSON, for any collector that takes them.

https://opentelemetry.io/docs/specs/otlp/
https://github.com/open-telemetry/opentelemetry-proto/blob/main/examples/logs.json
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.logs import SERVICE, Level, Line, Shipper

PLATFORM = Platform(
    name="OpenTelemetry (OTLP)",
    kind="devops",
    docs="https://opentelemetry.io/docs/specs/otlp/",
    tested="fake",
)
SEVERITY: dict[Level, int] = {"debug": 5, "info": 9, "warning": 13, "error": 17, "critical": 21}


class Settings(PlatformSettings):
    otlp_logs_endpoint: str
    # The whole value of the Authorization header, when the collector asks for one.
    otlp_authorization: SecretStr | None = None


@dataclass(frozen=True)
class Otlp:
    platform: str
    http: httpx.AsyncClient
    url: str
    headers: Mapping[str, str] = field(default_factory=dict[str, str], repr=False)

    async def send(self, lines: Sequence[Line]) -> None:
        scopes: dict[str, list[object]] = {}
        for line in lines:
            scopes.setdefault(line.logger, []).append(_record(line))
        body = {
            "resourceLogs": [
                {
                    "resource": {"attributes": [_attribute("service.name", SERVICE)]},
                    "scopeLogs": [
                        {"scope": {"name": name}, "logRecords": records}
                        for name, records in scopes.items()
                    ],
                }
            ]
        }
        request = self.http.build_request("POST", self.url, json=body, headers=dict(self.headers))
        response = await call(self.platform, self.http, request)
        answer = read_answer(self.platform, response)
        partial = answer.get("partialSuccess") if isinstance(answer, dict) else None
        # A count of 64 bits is a string in this JSON.
        if isinstance(partial, dict) and str(partial.get("rejectedLogRecords", "0")) != "0":
            raise PlatformError(self.platform, response.status_code, "lines_refused")


def _attribute(key: str, value: str) -> dict[str, object]:
    return {"key": key, "value": {"stringValue": value}}


def _record(line: Line) -> dict[str, object]:
    return {
        "timeUnixNano": str(int(line.time.timestamp() * 1_000_000) * 1000),
        "severityNumber": SEVERITY[line.level],
        "severityText": line.level.upper(),
        "body": {"stringValue": line.message},
        "attributes": [_attribute(name, value) for name, value in line.fields.items()],
    }


def connect(http: httpx.AsyncClient) -> Shipper:
    settings = Settings.read()
    token = settings.otlp_authorization
    headers = {"Authorization": token.get_secret_value()} if token else {}
    return Otlp(PLATFORM.name, http, settings.otlp_logs_endpoint, headers)
