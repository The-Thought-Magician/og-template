"""Amazon Route 53. A write is one batch that deletes the old set exactly as read and creates the
new one, so Amazon refuses it when the set changed in between.

Alias, weighted, failover and other routed sets are not written.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlencode
from xml.etree import ElementTree
from xml.sax.saxutils import escape

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call
from app.platforms.aws import sign
from app.platforms.dns import Dns, DnsRefused, RecordSet, SetBased, absolute, relative

PLATFORM = Platform(
    name="Amazon Route 53",
    kind="devops",
    docs="https://docs.aws.amazon.com/Route53/latest/APIReference/API_ChangeResourceRecordSets.html",
    tested="fake",
)
NAMESPACE = "https://route53.amazonaws.com/doc/2013-04-01/"
SIMPLE = {"Name", "Type", "TTL", "ResourceRecords"}


class Settings(PlatformSettings):
    route53_hosted_zone_id: str
    route53_access_key_id: SecretStr
    route53_secret_access_key: SecretStr
    route53_session_token: SecretStr | None = None


def _set(element: ElementTree.Element, zone: str) -> RecordSet:
    fields = {child.tag.rpartition("}")[2] for child in element}
    # Amazon writes * as an escape.
    name = (element.findtext("{*}Name") or "").replace("\\052", "*")
    return RecordSet(
        relative(name, zone),
        element.findtext("{*}Type") or "",
        int(element.findtext("{*}TTL") or 0),
        tuple(
            v.text or "" for v in element.findall("{*}ResourceRecords/{*}ResourceRecord/{*}Value")
        ),
        fields <= SIMPLE,
    )


def _xml(zone: str, record_set: RecordSet) -> str:
    values = "".join(
        f"<ResourceRecord><Value>{escape(value)}</Value></ResourceRecord>"
        for value in record_set.values
    )
    return (
        f"<ResourceRecordSet><Name>{escape(absolute(record_set.name, zone))}.</Name>"
        f"<Type>{escape(record_set.type)}</Type><TTL>{record_set.ttl}</TTL>"
        f"<ResourceRecords>{values}</ResourceRecords></ResourceRecordSet>"
    )


@dataclass(frozen=True)
class Route53(SetBased):
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, method: str, query: str = "", content: str = "") -> httpx.Response:
        settings = self.settings
        url = (
            f"https://route53.amazonaws.com/2013-04-01/hostedzone/"
            f"{settings.route53_hosted_zone_id}/rrset{query}"
        )
        headers = {"Content-Type": "application/xml"} if content else {}
        session = settings.route53_session_token
        headers |= sign(
            method,
            httpx.URL(url),
            headers,
            content.encode(),
            access_key=settings.route53_access_key_id.get_secret_value(),
            secret_key=settings.route53_secret_access_key.get_secret_value(),
            # Route 53 is one service for all regions, signed as this one.
            region="us-east-1",
            service="route53",
            when=datetime.now(UTC),
            session_token=session.get_secret_value() if session else None,
        )
        request = self.http.build_request(method, url, content=content, headers=headers)
        return await call(PLATFORM.name, self.http, request)

    async def sets(self, zone: str) -> list[RecordSet]:
        found: list[RecordSet] = []
        query = ""
        while True:
            response = await self._send("GET", query)
            try:
                root = ElementTree.fromstring(response.content)
                truncated = root.findtext("{*}IsTruncated")
                if truncated not in ("true", "false"):
                    raise ValueError
                found += [
                    _set(element, zone)
                    for element in root.findall("{*}ResourceRecordSets/{*}ResourceRecordSet")
                ]
            except (ElementTree.ParseError, ValueError):
                raise PlatformError(
                    PLATFORM.name, response.status_code, "unexpected_answer"
                ) from None
            if truncated == "false":
                return found
            following = {
                "name": root.findtext("{*}NextRecordName"),
                "type": root.findtext("{*}NextRecordType"),
                "identifier": root.findtext("{*}NextRecordIdentifier"),
            }
            query = "?" + urlencode({k: v for k, v in following.items() if v})

    async def write(self, zone: str, old: RecordSet | None, new: RecordSet | None) -> None:
        if old and not old.raw:
            raise DnsRefused("That set is an alias or routed, so it is left alone.")
        changes = "".join(
            f"<Change><Action>{action}</Action>{_xml(zone, record_set)}</Change>"
            for action, record_set in (("DELETE", old), ("CREATE", new))
            if record_set
        )
        body = (
            f'<ChangeResourceRecordSetsRequest xmlns="{NAMESPACE}"><ChangeBatch>'
            f"<Changes>{changes}</Changes></ChangeBatch></ChangeResourceRecordSetsRequest>"
        )
        await self._send("POST", "", body)


def connect(http: httpx.AsyncClient) -> Dns:
    return Route53(http, Settings.read())
