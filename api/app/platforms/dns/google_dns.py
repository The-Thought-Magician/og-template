"""Google Cloud DNS. A write is one change that removes the old set exactly as read and adds the
new one, so Google refuses it when the set changed in between.

A set with a routing policy is not written.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlencode

import httpx

from app.platforms import Platform, PlatformError, call, gcp
from app.platforms.dns import Dns, DnsRefused, RecordSet, SetBased, absolute, relative
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Google Cloud DNS",
    kind="devops",
    docs="https://cloud.google.com/dns/docs/reference/v1/changes/create",
    tested="fake",
)
SCOPE = "https://www.googleapis.com/auth/ndev.clouddns.readwrite"
SIMPLE = {"name", "type", "ttl", "rrdatas", "kind", "signatureRrdatas"}


class Settings(gcp.Settings):
    google_dns_project: str
    google_dns_zone: str


@dataclass(frozen=True)
class GoogleDns(SetBased):
    http: httpx.AsyncClient
    tokens: Tokens
    base: str

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        token = await self.tokens.get(datetime.now(UTC))
        request = self.http.build_request(
            method,
            f"{self.base}/{path}",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        return await call(PLATFORM.name, self.http, request)

    async def sets(self, zone: str) -> list[RecordSet]:
        found: list[RecordSet] = []
        path = "rrsets"
        while path:
            response = await self._send("GET", path)
            try:
                answer = response.json()
                found += [
                    RecordSet(
                        relative(row["name"], zone),
                        row["type"],
                        row.get("ttl", 0),
                        tuple(row.get("rrdatas", [])),
                        row,
                    )
                    for row in answer["rrsets"]
                ]
                token = answer.get("nextPageToken")
            except (ValueError, LookupError, TypeError, AttributeError):
                raise PlatformError(
                    PLATFORM.name, response.status_code, "unexpected_answer"
                ) from None
            path = f"rrsets?{urlencode({'pageToken': token})}" if token else ""
        return found

    async def write(self, zone: str, old: RecordSet | None, new: RecordSet | None) -> None:
        body: dict[str, object] = {}
        if old:
            row = old.raw
            if not isinstance(row, dict) or set(row) - SIMPLE:
                raise DnsRefused("That set has a routing policy or more, so it is left alone.")
            body["deletions"] = [row]
        if new:
            added = {
                "name": f"{absolute(new.name, zone)}.",
                "type": new.type,
                "ttl": new.ttl,
                "rrdatas": list(new.values),
            }
            body = {"additions": [added], **body}
        await self._send("POST", "changes", body)


def connect(http: httpx.AsyncClient) -> Dns:
    settings = Settings.read()
    base = (
        f"https://dns.googleapis.com/dns/v1/projects/{settings.google_dns_project}"
        f"/managedZones/{settings.google_dns_zone}"
    )
    return GoogleDns(http, gcp.tokens(http, settings, SCOPE), base)
