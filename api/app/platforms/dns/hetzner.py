"""Hetzner DNS, through the Cloud API. Each record's comment is sent back with it.

A write is an action that Hetzner finishes after it answers, so list the zone to see it.
"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call
from app.platforms.dns import Dns, RecordSet, SetBased

PLATFORM = Platform(
    name="Hetzner DNS",
    kind="devops",
    docs="https://docs.hetzner.cloud/reference/cloud#tag/zone-rrsets",
    tested="fake",
)


class Settings(PlatformSettings):
    hetzner_dns_token: SecretStr


@dataclass(frozen=True)
class Hetzner(SetBased):
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, method: str, zone: str, tail: str, body: object = None) -> httpx.Response:
        token = self.settings.hetzner_dns_token.get_secret_value()
        request = self.http.build_request(
            method,
            f"https://api.hetzner.cloud/v1/zones/{zone}/rrsets{tail}",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        return await call(PLATFORM.name, self.http, request)

    async def sets(self, zone: str) -> list[RecordSet]:
        found: list[RecordSet] = []
        page: int | None = 1
        while page:
            response = await self._send("GET", zone, f"?page={page}&per_page=50")
            try:
                answer = response.json()
                found += [
                    RecordSet(
                        row["name"],
                        row["type"],
                        # None means the zone's default.
                        row["ttl"] or 0,
                        tuple(record["value"] for record in row["records"]),
                        {record["value"]: record for record in row["records"]},
                    )
                    for row in answer["rrsets"]
                ]
                page = answer["meta"]["pagination"]["next_page"]
            except (ValueError, LookupError, TypeError):
                raise PlatformError(
                    PLATFORM.name, response.status_code, "unexpected_answer"
                ) from None
        return found

    async def write(self, zone: str, old: RecordSet | None, new: RecordSet | None) -> None:
        kept = new or old
        assert kept
        tail = f"/{kept.name}/{kept.type}"
        if new is None:
            await self._send("DELETE", zone, tail)
            return
        known = old.raw if old and isinstance(old.raw, dict) else {}
        records = [known.get(value, {"value": value}) for value in new.values]
        if old is None:
            body = {"name": new.name, "type": new.type, "ttl": new.ttl, "records": records}
            await self._send("POST", zone, "", body)
            return
        await self._send("POST", zone, f"{tail}/actions/set_records", {"records": records})
        if new.ttl != old.ttl:
            await self._send("POST", zone, f"{tail}/actions/change_ttl", {"ttl": new.ttl})


def connect(http: httpx.AsyncClient) -> Dns:
    return Hetzner(http, Settings.read())
