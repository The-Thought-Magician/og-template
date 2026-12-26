"""Azure DNS. A write carries the set's etag, so Azure refuses it when the set changed since the
read, and sends back the set's metadata.

A, AAAA, CNAME, MX, NS and TXT sets can be written. An alias set is not.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from app.platforms import Platform, PlatformError, azure, call
from app.platforms.dns import Dns, DnsRefused, RecordSet, SetBased
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Azure DNS",
    kind="devops",
    docs="https://learn.microsoft.com/en-us/rest/api/dns/record-sets/create-or-update?view=rest-dns-2018-05-01",
    tested="fake",
)
SCOPE = "https://management.azure.com/.default"
FIELDS = {
    "A": "ARecords",
    "AAAA": "AAAARecords",
    "CNAME": "CNAMERecord",
    "MX": "MXRecords",
    "NS": "NSRecords",
    "TXT": "TXTRecords",
}


class Settings(azure.Settings):
    azure_dns_subscription_id: str
    azure_dns_resource_group: str


def _value(kind: str, record: dict[str, Any]) -> str:
    match kind:
        case "A":
            return str(record["ipv4Address"])
        case "AAAA":
            return str(record["ipv6Address"])
        case "CNAME":
            return str(record["cname"])
        case "MX":
            return f"{record['preference']} {record['exchange']}"
        case "NS":
            return str(record["nsdname"])
        case _:
            return "".join(record["value"])


def _record(kind: str, value: str) -> dict[str, object]:
    match kind:
        case "A":
            return {"ipv4Address": value}
        case "AAAA":
            return {"ipv6Address": value}
        case "CNAME":
            return {"cname": value}
        case "MX":
            preference, _, exchange = value.partition(" ")
            if not preference.isdigit() or not exchange:
                raise DnsRefused("An MX value is a priority and a name, such as '10 mail.x.com.'.")
            return {"preference": int(preference), "exchange": exchange}
        case "NS":
            return {"nsdname": value}
        case _:
            # One string in a TXT record holds 255 characters at most.
            return {"value": [value[start : start + 255] for start in range(0, len(value), 255)]}


def _set(row: dict[str, Any]) -> RecordSet:
    kind = str(row["type"]).rpartition("/")[2]
    properties = row["properties"]
    found = properties.get(FIELDS.get(kind, ""))
    records = [found] if isinstance(found, dict) else found or []
    # A value keeps its own record object, so one that stays is sent back as it was.
    values = {_value(kind, record): record for record in records}
    return RecordSet(str(row["name"]), kind, properties["TTL"], tuple(values), (row, values))


@dataclass(frozen=True)
class AzureDns(SetBased):
    http: httpx.AsyncClient
    tokens: Tokens
    settings: Settings

    async def _send(
        self,
        method: str,
        zone: str,
        path: str,
        body: object = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        settings = self.settings
        token = await self.tokens.get(datetime.now(UTC))
        url = (
            f"https://management.azure.com/subscriptions/{settings.azure_dns_subscription_id}"
            f"/resourceGroups/{settings.azure_dns_resource_group}"
            f"/providers/Microsoft.Network/dnsZones/{zone}/{path}?api-version=2018-05-01"
        )
        request = self.http.build_request(
            method, url, json=body, headers={"Authorization": f"Bearer {token}"} | (headers or {})
        )
        return await call(PLATFORM.name, self.http, request)

    async def sets(self, zone: str) -> list[RecordSet]:
        found: list[RecordSet] = []
        response = await self._send("GET", zone, "recordsets")
        while True:
            try:
                answer = response.json()
                found += [_set(row) for row in answer["value"]]
                following = str(answer.get("nextLink") or "")
            except (ValueError, LookupError, TypeError, AttributeError):
                raise PlatformError(
                    PLATFORM.name, response.status_code, "unexpected_answer"
                ) from None
            if not following:
                return found
            # The next page's address comes from the answer, so the token must not follow it away.
            if not following.startswith("https://management.azure.com/"):
                raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
            token = await self.tokens.get(datetime.now(UTC))
            request = self.http.build_request(
                "GET", following, headers={"Authorization": f"Bearer {token}"}
            )
            response = await call(PLATFORM.name, self.http, request)

    async def write(self, zone: str, old: RecordSet | None, new: RecordSet | None) -> None:
        kept = new or old
        assert kept
        if kept.type not in FIELDS:
            raise DnsRefused(f"Azure {kept.type} sets are not written here.")
        row: dict[str, Any] = {}
        originals: dict[str, object] = {}
        if old:
            assert isinstance(old.raw, tuple)
            row, originals = old.raw
        if "targetResource" in row.get("properties", {}) and row["properties"]["targetResource"]:
            raise DnsRefused("That set is an alias, so it is left alone.")
        match_header = {"If-Match": str(row["etag"])} if old else {"If-None-Match": "*"}
        path = f"{kept.type}/{kept.name}"
        if new is None:
            await self._send("DELETE", zone, path, headers=match_header)
            return
        records = [originals.get(value) or _record(new.type, value) for value in new.values]
        if new.type == "CNAME" and len(records) != 1:
            raise DnsRefused("A CNAME set holds one value.")
        properties: dict[str, object] = {"TTL": new.ttl}
        if metadata := row.get("properties", {}).get("metadata"):
            properties["metadata"] = metadata
        properties[FIELDS[new.type]] = records[0] if new.type == "CNAME" else records
        await self._send("PUT", zone, path, {"properties": properties}, match_header)


def connect(http: httpx.AsyncClient) -> Dns:
    settings = Settings.read()
    return AzureDns(http, azure.tokens(http, settings, SCOPE), settings)
