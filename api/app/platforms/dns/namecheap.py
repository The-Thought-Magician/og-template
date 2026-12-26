"""Namecheap DNS.

Namecheap has no call for one record: setHosts replaces every record of the domain, and MX
records live or die with the domain's EmailType. So a change reads all records, sends every one
of them back with the one change and the same EmailType, reads them again and compares. Nothing
is written when a record or a setting is found that setHosts could not be given back exactly.
A change made in Namecheap's panel between the read and the write is lost; the API has no lock.

The page at namecheap.com refuses automated readers, so this follows Namecheap's own SDK.
https://github.com/namecheap/go-namecheap-sdk/blob/master/docs/namecheap-api-v2.md
https://github.com/namecheap/go-namecheap-sdk/blob/master/namecheap/domains_dns_email_type.go
"""

from dataclasses import dataclass, replace
from typing import ClassVar
from xml.etree import ElementTree

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call
from app.platforms.dns import Change, Dns, DnsRefused, Record, find

PLATFORM = Platform(
    name="Namecheap",
    kind="devops",
    docs="https://github.com/namecheap/go-namecheap-sdk/blob/master/docs/namecheap-api-v2.md",
    tested="fake",
)
# CAA is left out: setHosts takes its flag and tag apart from the record, so it cannot be
# given back as read.
TYPES = frozenset({"A", "AAAA", "ALIAS", "CNAME", "MX", "MXE", "NS", "TXT", "URL", "URL301"})
EMAIL_TYPES = frozenset({"NONE", "MXE", "MX", "FWD", "OX", "GMAIL"})
# The EmailTypes under which Namecheap keeps each mail record. Elsewhere it drops it silently.
KEPT_UNDER = {"MX": {"MX"}, "MXE": {"MXE", "MX"}}
# Every attribute Namecheap's SDK knows on a host. Another one could be lost by a write.
ATTRIBUTES = frozenset(
    {
        "HostId",
        "Name",
        "Type",
        "Address",
        "MXPref",
        "TTL",
        "AssociatedAppTitle",
        "FriendlyName",
        "IsActive",
        "IsDDNSEnabled",
    }
)


class Settings(PlatformSettings):
    namecheap_api_user: str
    namecheap_api_key: SecretStr
    # The address Namecheap has on its list for this key.
    namecheap_client_ip: str
    namecheap_url: str = "https://api.namecheap.com/xml.response"


@dataclass(frozen=True)
class Zone:
    records: list[Record]
    email_type: str | None
    # Why this zone cannot be written back, when it cannot.
    unwritable: str | None


def _unwritable(host: dict[str, str], email_type: str) -> str | None:
    name, kind = host.get("Name"), host.get("Type")
    if set(host) - ATTRIBUTES:
        return f"the record {name} {kind} has a setting this command does not know"
    if kind not in TYPES:
        return f"the record {name} is of type {kind}, which cannot be written back exactly"
    if host.get("IsActive", "true").lower() != "true":
        return f"the record {name} {kind} is switched off, and a write would switch it on"
    if host.get("IsDDNSEnabled", "false").lower() != "false":
        return f"the record {name} {kind} uses dynamic DNS"
    if host.get("FriendlyName"):
        return f"the record {name} {kind} has a friendly name, which cannot be sent back"
    if kind in KEPT_UNDER and email_type not in KEPT_UNDER[kind]:
        return f"Namecheap would drop the {kind} record under EmailType {email_type}"
    return None


@dataclass(frozen=True)
class Namecheap:
    shared_ttl: ClassVar[bool] = False
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, command: str, zone: str, fields: dict[str, str]) -> ElementTree.Element:
        settings = self.settings
        sld, _, tld = zone.rstrip(".").partition(".")
        if not tld:
            raise DnsRefused("The zone is a registered domain, such as example.com.")
        user = settings.namecheap_api_user
        # Sent as a form, so the key is in no address. Never sent again when it fails.
        request = self.http.build_request(
            "POST",
            settings.namecheap_url,
            data={
                "ApiUser": user,
                "ApiKey": settings.namecheap_api_key.get_secret_value(),
                "UserName": user,
                "ClientIp": settings.namecheap_client_ip,
                "Command": f"namecheap.domains.dns.{command}",
                "SLD": sld,
                "TLD": tld,
                **fields,
            },
        )
        response = await call(PLATFORM.name, self.http, request)
        try:
            root = ElementTree.fromstring(response.content)
        except ElementTree.ParseError:
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer") from None
        # A refusal comes with status 200.
        if root.get("Status") != "OK":
            error = root.find("{*}Errors/{*}Error")
            code = error.get("Number") if error is not None else None
            raise PlatformError(PLATFORM.name, response.status_code, code or "unexpected_answer")
        return root

    async def _read(self, zone: str) -> Zone:
        root = await self._send("getHosts", zone, {})
        result = root.find("{*}CommandResponse/{*}DomainDNSGetHostsResult")
        if result is None or result.get("Domain", "").lower() != zone.rstrip(".").lower():
            raise PlatformError(PLATFORM.name, 200, "unexpected_answer")
        if result.get("IsUsingOurDNS", "").lower() != "true":
            raise DnsRefused("This domain does not use Namecheap's DNS, so its records are unused.")
        email_type = result.get("EmailType", "")
        unwritable = None
        if email_type not in EMAIL_TYPES:
            unwritable = f"Namecheap gave the EmailType {email_type or 'nothing'}"
        records: list[Record] = []
        for element in result:
            host = element.attrib
            # A child that is not read would be lost by the next write.
            if element.tag.rpartition("}")[2].lower() != "host" or not (
                host.get("Name") and host.get("Type") and host.get("Address")
            ):
                raise DnsRefused("The zone holds something this command cannot read.")
            ttl, preference = host.get("TTL", ""), host.get("MXPref", "")
            if not ttl.isdigit() or (host["Type"] == "MX" and not preference.isdigit()):
                raise DnsRefused("The zone holds something this command cannot read.")
            records.append(
                Record(
                    host["Name"],
                    host["Type"],
                    host["Address"],
                    int(ttl),
                    int(preference) if host["Type"] == "MX" else None,
                )
            )
            unwritable = unwritable or _unwritable(host, email_type)
        return Zone(records, email_type, unwritable)

    async def records(self, zone: str) -> list[Record]:
        return (await self._read(zone)).records

    async def apply(self, zone: str, change: Change) -> None:
        read = await self._read(zone)
        if read.unwritable:
            raise DnsRefused(f"Nothing was written: {read.unwritable}.")
        if not read.records:
            # An empty read could be an answer this cannot parse, and a write would erase the rest.
            raise DnsRefused(
                "Nothing was written: no records were read. Add the first one by hand."
            )
        records = _changed(read.records, change)
        if not records:
            raise DnsRefused("Nothing was written: this would remove every record.")
        email_type = read.email_type
        assert email_type
        fields = {"EmailType": email_type}
        for number, record in enumerate(records, 1):
            if record.type not in TYPES:
                raise DnsRefused(f"Nothing was written: {record.type} records cannot be written.")
            if record.type in KEPT_UNDER and email_type not in KEPT_UNDER[record.type]:
                raise DnsRefused(
                    f"Nothing was written: Namecheap would drop the {record.type} record under "
                    f"EmailType {email_type}. Change the mail settings in Namecheap first."
                )
            fields |= {
                f"HostName{number}": record.name,
                f"RecordType{number}": record.type,
                f"Address{number}": record.value,
                f"TTL{number}": str(record.ttl),
            }
            if record.priority is not None:
                fields[f"MXPref{number}"] = str(record.priority)
        root = await self._send("setHosts", zone, fields)
        done = root.find("{*}CommandResponse/{*}DomainDNSSetHostsResult")
        if done is None or done.get("IsSuccess", "").lower() != "true":
            raise PlatformError(PLATFORM.name, 200, "not_saved")
        after = await self._read(zone)
        if after.email_type != email_type or _sorted(after.records) != _sorted(records):
            raise DnsRefused(
                "The zone after the write is not what was sent. Compare it with the records "
                "printed above and repair it in Namecheap."
            )


def _changed(records: list[Record], change: Change) -> list[Record]:
    """All records with the one change made. A changed record keeps its place."""
    wanted = change.after
    if wanted and wanted.type == "MX" and wanted.priority is None:
        raise DnsRefused("An MX record needs --priority.")
    current = find(records, change)
    if current is None:
        assert wanted
        return [*records, replace(wanted, ttl=wanted.ttl or 1799)]
    place = records.index(current)
    kept = [replace(wanted, ttl=wanted.ttl or current.ttl)] if wanted else []
    return [*records[:place], *kept, *records[place + 1 :]]


def _sorted(records: list[Record]) -> list[tuple[str, str, str, int, int]]:
    # Namecheap may add or drop the final dot of a name it was given.
    return sorted(
        (r.name.lower(), r.type, r.value.removesuffix("."), r.ttl or 0, r.priority or 0)
        for r in records
    )


def connect(http: httpx.AsyncClient) -> Dns:
    return Namecheap(http, Settings.read())
