"""Gandi LiveDNS. A write replaces one name and type."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call
from app.platforms.dns import Dns, RecordSet, SetBased

PLATFORM = Platform(
    name="Gandi LiveDNS",
    kind="devops",
    docs="https://api.gandi.net/docs/livedns/",
    tested="fake",
)


class Settings(PlatformSettings):
    gandi_token: SecretStr


@dataclass(frozen=True)
class Gandi(SetBased):
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, method: str, zone: str, tail: str, body: object = None) -> httpx.Response:
        token = self.settings.gandi_token.get_secret_value()
        request = self.http.build_request(
            method,
            f"https://api.gandi.net/v5/livedns/domains/{zone}/records{tail}",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        return await call(PLATFORM.name, self.http, request)

    async def sets(self, zone: str) -> list[RecordSet]:
        response = await self._send("GET", zone, "")
        try:
            return [
                RecordSet(
                    row["rrset_name"],
                    row["rrset_type"],
                    row["rrset_ttl"],
                    tuple(row["rrset_values"]),
                )
                for row in response.json()
            ]
        except (ValueError, LookupError, TypeError):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer") from None

    async def write(self, zone: str, old: RecordSet | None, new: RecordSet | None) -> None:
        kept = new or old
        assert kept
        tail = f"/{kept.name}/{kept.type}"
        if new is None:
            await self._send("DELETE", zone, tail)
            return
        body: dict[str, object] = {"rrset_values": list(new.values), "rrset_ttl": new.ttl}
        if old is None:
            body |= {"rrset_name": new.name, "rrset_type": new.type}
            await self._send("POST", zone, "", body)
        else:
            await self._send("PUT", zone, tail, body)


def connect(http: httpx.AsyncClient) -> Dns:
    return Gandi(http, Settings.read())
