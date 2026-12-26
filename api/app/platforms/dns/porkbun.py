"""Porkbun DNS. An edit sends the whole record, and leaves its notes as they are."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.dns import Dns, PerRecord, Record, relative

PLATFORM = Platform(
    name="Porkbun",
    kind="devops",
    docs="https://porkbun.com/api/json/v3/spec",
    tested="fake",
)


class Settings(PlatformSettings):
    porkbun_api_key: SecretStr
    porkbun_secret_api_key: SecretStr


@dataclass(frozen=True)
class Porkbun(PerRecord):
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"https://api.porkbun.com/api/json/v3/dns/{path}",
            json=body,
            headers={
                "X-API-Key": self.settings.porkbun_api_key.get_secret_value(),
                "X-Secret-API-Key": self.settings.porkbun_secret_api_key.get_secret_value(),
            },
        )
        response = await call(PLATFORM.name, self.http, request)
        if read_answer(PLATFORM.name, response, "status") != "SUCCESS":
            raise PlatformError(PLATFORM.name, response.status_code, "refused")
        return response

    async def records(self, zone: str) -> list[Record]:
        response = await self._send("GET", f"retrieve/{zone}")
        try:
            return [
                Record(
                    relative(row["name"], zone),
                    row["type"],
                    row["content"],
                    int(row["ttl"]),
                    int(row["prio"] or 0) if row["type"] == "MX" else None,
                    str(row["id"]),
                )
                for row in response.json()["records"]
            ]
        except (ValueError, LookupError, TypeError):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer") from None

    def _body(self, record: Record) -> dict[str, object]:
        # A left out name means the zone itself, so the name is always sent.
        body: dict[str, object] = {
            "name": "" if record.name == "@" else record.name,
            "type": record.type,
            "content": record.value,
        }
        if record.ttl:
            body["ttl"] = record.ttl
        if record.priority is not None:
            body["prio"] = record.priority
        return body

    async def create(self, zone: str, record: Record) -> None:
        await self._send("POST", f"create/{zone}", self._body(record))

    async def update(self, zone: str, before: Record, after: Record) -> None:
        body = self._body(after)
        body.setdefault("ttl", before.ttl)
        await self._send("POST", f"edit/{zone}/{before.ref}", body)

    async def delete(self, zone: str, record: Record) -> None:
        await self._send("POST", f"delete/{zone}/{record.ref}", {})


def connect(http: httpx.AsyncClient) -> Dns:
    return Porkbun(http, Settings.read())
