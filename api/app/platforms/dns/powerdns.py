"""A PowerDNS authoritative server, through its HTTP API.

A set with a disabled record is not written, since that state cannot be sent back exactly.
Comments stay, as the write does not mention them.
"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call
from app.platforms.dns import Dns, DnsRefused, RecordSet, SetBased, absolute, relative

PLATFORM = Platform(
    name="PowerDNS",
    kind="devops",
    docs="https://doc.powerdns.com/authoritative/http-api/zone.html",
    tested="fake",
)


class Settings(PlatformSettings):
    powerdns_url: str
    powerdns_api_key: SecretStr
    powerdns_server: str = "localhost"


@dataclass(frozen=True)
class PowerDns(SetBased):
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, method: str, zone: str, body: object = None) -> httpx.Response:
        settings = self.settings
        base = settings.powerdns_url.rstrip("/")
        request = self.http.build_request(
            method,
            f"{base}/api/v1/servers/{settings.powerdns_server}/zones/{zone.rstrip('.')}.",
            json=body,
            headers={"X-API-Key": settings.powerdns_api_key.get_secret_value()},
        )
        return await call(PLATFORM.name, self.http, request)

    async def sets(self, zone: str) -> list[RecordSet]:
        response = await self._send("GET", zone)
        try:
            return [
                RecordSet(
                    relative(row["name"], zone),
                    row["type"],
                    row["ttl"],
                    tuple(record["content"] for record in row["records"]),
                    any(record["disabled"] for record in row["records"]),
                )
                for row in response.json()["rrsets"]
                if row["records"]
            ]
        except (ValueError, LookupError, TypeError):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer") from None

    async def write(self, zone: str, old: RecordSet | None, new: RecordSet | None) -> None:
        kept = new or old
        assert kept
        if old and old.raw:
            raise DnsRefused("That set has a disabled record, so it is left alone.")
        row: dict[str, object] = {"name": f"{absolute(kept.name, zone)}.", "type": kept.type}
        if new is None:
            row["changetype"] = "DELETE"
        else:
            row |= {
                "ttl": new.ttl,
                "changetype": "REPLACE",
                "records": [{"content": value, "disabled": False} for value in new.values],
            }
        await self._send("PATCH", zone, {"rrsets": [row]})


def connect(http: httpx.AsyncClient) -> Dns:
    return PowerDns(http, Settings.read())
