"""DNSimple zone records. A change is a partial update, so regions stay."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call
from app.platforms.dns import Dns, DnsRefused, PerRecord, Record

PLATFORM = Platform(
    name="DNSimple",
    kind="devops",
    docs="https://developer.dnsimple.com/v2/zones/records/",
    tested="fake",
)


class Settings(PlatformSettings):
    dnsimple_token: SecretStr
    dnsimple_account_id: str


@dataclass(frozen=True)
class DNSimple(PerRecord):
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, method: str, zone: str, tail: str, body: object = None) -> httpx.Response:
        account = self.settings.dnsimple_account_id
        token = self.settings.dnsimple_token.get_secret_value()
        request = self.http.build_request(
            method,
            f"https://api.dnsimple.com/v2/{account}/zones/{zone}/records{tail}",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        return await call(PLATFORM.name, self.http, request)

    async def records(self, zone: str) -> list[Record]:
        found: list[Record] = []
        page, pages = 1, 1
        while page <= pages:
            response = await self._send("GET", zone, f"?page={page}&per_page=100")
            try:
                answer = response.json()
                pages = int(answer["pagination"]["total_pages"])
                found += [
                    Record(
                        row["name"] or "@",
                        row["type"],
                        row["content"],
                        row["ttl"],
                        row["priority"] if row["type"] == "MX" else None,
                        # A system record is DNSimple's own and takes no change.
                        "" if row["system_record"] else str(row["id"]),
                    )
                    for row in answer["data"]
                ]
            except (ValueError, LookupError, TypeError):
                raise PlatformError(
                    PLATFORM.name, response.status_code, "unexpected_answer"
                ) from None
            page += 1
        return found

    def _body(self, record: Record) -> dict[str, object]:
        body: dict[str, object] = {"content": record.value}
        if record.ttl:
            body["ttl"] = record.ttl
        if record.priority is not None:
            body["priority"] = record.priority
        return body

    async def create(self, zone: str, record: Record) -> None:
        name = "" if record.name == "@" else record.name
        body = {"type": record.type, "name": name} | self._body(record)
        await self._send("POST", zone, "", body)

    async def update(self, zone: str, before: Record, after: Record) -> None:
        await self._send("PATCH", zone, f"/{_own(before)}", self._body(after))

    async def delete(self, zone: str, record: Record) -> None:
        await self._send("DELETE", zone, f"/{_own(record)}")


def _own(record: Record) -> str:
    if not record.ref:
        raise DnsRefused("DNSimple keeps that record itself, so it cannot be changed.")
    return record.ref


def connect(http: httpx.AsyncClient) -> Dns:
    return DNSimple(http, Settings.read())
