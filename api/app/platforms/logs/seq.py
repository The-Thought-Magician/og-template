"""Seq, as compact log event format (CLEF)."""

import json
from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.logs import Line, Shipper

PLATFORM = Platform(
    name="Seq",
    kind="devops",
    docs="https://datalust.co/docs/posting-raw-events",
    tested="fake",
)


class Settings(PlatformSettings):
    seq_url: str
    seq_api_key: SecretStr | None = None


@dataclass(frozen=True)
class Seq:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, lines: Sequence[Line]) -> None:
        events = ""
        for line in lines:
            document = line.document
            event = {"@t": line.time.isoformat(), "@m": document.pop("message")}
            event["@l"] = document.pop("level")
            events += json.dumps(event | document) + "\n"
        headers = {"Content-Type": "application/vnd.serilog.clef"}
        if key := self.settings.seq_api_key:
            headers["X-Seq-ApiKey"] = key.get_secret_value()
        url = f"{self.settings.seq_url.rstrip('/')}/ingest/clef"
        request = self.http.build_request("POST", url, content=events, headers=headers)
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Shipper:
    return Seq(http, Settings.read())
