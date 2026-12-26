"""deSEC. A write replaces one name and type."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call
from app.platforms.dns import Dns, RecordSet, SetBased

PLATFORM = Platform(
    name="deSEC",
    kind="devops",
    docs="https://desec.readthedocs.io/en/latest/dns/rrsets.html",
    tested="fake",
)


class Settings(PlatformSettings):
    desec_token: SecretStr


@dataclass(frozen=True)
class DeSec(SetBased):
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, method: str, url: str, body: object = None) -> httpx.Response:
        token = self.settings.desec_token.get_secret_value()
        request = self.http.build_request(
            method, url, json=body, headers={"Authorization": f"Token {token}"}
        )
        return await call(PLATFORM.name, self.http, request)

    def _url(self, zone: str) -> str:
        return f"https://desec.io/api/v1/domains/{zone}/rrsets/"

    async def sets(self, zone: str) -> list[RecordSet]:
        found: list[RecordSet] = []
        url = f"{self._url(zone)}?cursor="
        while url:
            response = await self._send("GET", url)
            try:
                found += [
                    RecordSet(row["subname"] or "@", row["type"], row["ttl"], tuple(row["records"]))
                    for row in response.json()
                ]
            except (ValueError, LookupError, TypeError):
                raise PlatformError(
                    PLATFORM.name, response.status_code, "unexpected_answer"
                ) from None
            url = response.links.get("next", {}).get("url", "")
            # The next page's address comes from the answer, so the token must not follow it away.
            if url and not url.startswith("https://desec.io/"):
                raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        return found

    async def write(self, zone: str, old: RecordSet | None, new: RecordSet | None) -> None:
        kept = new or old
        assert kept
        url = f"{self._url(zone)}{kept.name}/{kept.type}/"
        if new is None:
            await self._send("DELETE", url)
        elif old is None:
            subname = "" if new.name == "@" else new.name
            body = {"subname": subname, "type": new.type, "ttl": new.ttl}
            await self._send("POST", self._url(zone), body | {"records": list(new.values)})
        else:
            await self._send("PATCH", url, {"records": list(new.values), "ttl": new.ttl})


def connect(http: httpx.AsyncClient) -> Dns:
    return DeSec(http, Settings.read())
