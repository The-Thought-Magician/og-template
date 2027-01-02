"""Graylog, through its GELF HTTP input. Each line is one POST, which the input answers with 202."""

from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, ServerAddress, call
from app.platforms.logs import Line, Shipper

PLATFORM = Platform(
    name="Graylog",
    kind="devops",
    docs="https://go2docs.graylog.org/current/getting_in_log_data/gelf.html",
    tested="fake",
)


class Settings(PlatformSettings):
    graylog_url: ServerAddress
    # Both are needed together when the GELF input asks for a header.
    graylog_auth_name: str | None = None
    graylog_auth_value: SecretStr | None = None


def _body(line: Line) -> dict[str, str]:
    document = line.document
    body = {
        "short_message": document.pop("message"),
        "host": document.pop("service"),
        "facility": document.pop("logger"),
    }
    for name, value in document.items():
        # GELF names added fields with a leading _, and Graylog refuses a field called id.
        if name != "id":
            body[f"_{name}"] = value
    return body


@dataclass(frozen=True)
class Graylog:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, lines: Sequence[Line]) -> None:
        for line in lines:
            await call(PLATFORM.name, self.http, self._request(line))

    def _request(self, line: Line) -> httpx.Request:
        headers: dict[str, str] = {}
        name, value = self.settings.graylog_auth_name, self.settings.graylog_auth_value
        if name and value:
            headers[name] = value.get_secret_value()
        url = f"{self.settings.graylog_url}/gelf"
        return self.http.build_request("POST", url, json=_body(line), headers=headers)


def connect(http: httpx.AsyncClient) -> Shipper:
    return Graylog(http, Settings.read())
