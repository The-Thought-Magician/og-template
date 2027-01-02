"""The DNS step: add the records a mail domain needs, for our own server or for Stalwart.

It reads the zone through the DNS platform named in MAILSERVER_DNS_PROVIDER and prints the records
before and after. It writes only when --yes is on the command line.
It only adds records. A record that is already there is left alone.
A record of the same kind with another value, such as a second SPF record, is a conflict: nothing
is written, and the owner removes or changes it by hand.

Usage:
    python -m app.mailserver.dns_step --domain example.com
    python -m app.mailserver.dns_step --domain example.com --backend stalwart --yes

Exit codes: 0 when nothing was refused, 1 when a change was refused or failed, 2 when a setting is
missing.
"""

import argparse
import asyncio
import sys
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings as AppSettings
from app.mailserver import domains
from app.mailserver.backend import (
    DEFAULT_SELECTOR,
    BackendError,
    DomainKey,
    MailBackend,
    OwnBackend,
)
from app.mailserver.settings_dns import DnsStepSettings
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.settings_stalwart import StalwartSettings
from app.mailserver.stalwart import Stalwart
from app.platforms import PlatformError, connect, hide_addresses
from app.platforms.dns import Change, Dns, DnsRefused, Record


@dataclass(frozen=True)
class Plan:
    current: list[Record]
    changes: list[Change]
    conflicts: list[str]

    @property
    def after(self) -> list[Record]:
        return [*self.current, *(c.after for c in self.changes if c.after is not None)]


def desired(expected: dict[str, list[str]]) -> list[Record]:
    """The records of domains.expected_records, as platform records with names inside the zone."""
    out: list[Record] = []
    for key, values in expected.items():
        name, _, kind = key.rpartition(" ")
        for value in values:
            if kind == "MX":
                priority, _, host = value.partition(" ")
                out.append(Record(name, kind, host.rstrip("."), priority=int(priority)))
            else:
                out.append(Record(name, kind, value))
    return out


def _identity(record: Record) -> tuple[str, str, str]:
    """What makes two records the same: the name, the type and the value as it is sent."""
    name, kind = record.name.lower(), record.type
    text = record.value.strip().strip('"')
    if kind == "MX":
        priority, host = record.priority, text
        if priority is None:
            # Some platforms keep the priority inside the value, as "10 mail.example.com.".
            head, _, host = text.partition(" ")
            priority = int(head) if head.isdigit() else None
        return name, kind, f"{priority} {host.rstrip('.').lower()}"
    if kind == "CNAME":
        text = text.rstrip(".").lower()
    if text.lower().startswith("v=stsv1"):
        # The MTA-STS id is a time stamp, so only its version part says which record it is.
        text = "v=STSv1"
    return name, kind, text


def _tag(record: Record) -> str:
    """The version part of a TXT value, such as v=spf1, so that two records of one kind are seen."""
    return record.value.strip().strip('"').split(";")[0].split(" ")[0].lower()


def _clashes(have: Record, want: Record) -> bool:
    if have.name.lower() != want.name.lower() or have.type != want.type:
        return False
    return want.type != "TXT" or _tag(have) == _tag(want)


def make_plan(current: list[Record], wanted: list[Record]) -> Plan:
    present = {_identity(record) for record in current}
    changes: list[Change] = []
    conflicts: list[str] = []
    for want in wanted:
        if _identity(want) in present:
            continue
        clash = [f"{h.name} {h.type} {h.value}" for h in current if _clashes(h, want)]
        if clash:
            conflicts.extend(clash)
        else:
            changes.append(Change(None, want))
    return Plan(current, changes, conflicts)


def _show(title: str, records: list[Record]) -> None:
    print(title)
    if not records:
        print("  (none)")
    for record in records:
        priority = f"{record.priority} " if record.priority is not None else ""
        print(f"  {record.name:<24} {record.type:<6} {priority}{record.value}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.mailserver.dns_step")
    parser.add_argument("--domain", required=True, help="the mail domain, such as example.com")
    parser.add_argument("--backend", choices=("own", "stalwart"), default="own")
    parser.add_argument(
        "--yes", action="store_true", help="write the records (otherwise nothing is written)"
    )
    return parser


async def _step(
    args: argparse.Namespace,
    backend: MailBackend,
    mail: MailserverSettings,
    step: DnsStepSettings,
    http: httpx.AsyncClient,
    session: AsyncSession | None,
) -> int:
    domain = args.domain.strip().lower()
    key: DomainKey | None = await backend.domain_key(domain)
    if args.yes and (key is None or key.public is None):
        key = await backend.ensure_domain(domain)
        if session is not None:
            await session.commit()
    selector = key.selector if key else DEFAULT_SELECTOR
    public = key.public if key else None
    expected = domains.expected_records(mail.hostname, domain, selector, public, datetime.now(UTC))
    dns = connect("dns", step.provider, http, Dns)
    plan = make_plan(await dns.records(domain), desired(expected))
    _show("before", plan.current)
    _show("to add", [c.record for c in plan.changes])
    _show("after", plan.after)
    if public is None:
        print("No DKIM record: the domain has no public key yet.")
    if plan.conflicts:
        print("Conflicts, so nothing is written. Remove or change these by hand, then run again:")
        for line in plan.conflicts:
            print(f"  {line}")
        return 1
    if not args.yes:
        print("Nothing was written. Run again with --yes to add the records above.")
        return 0
    for change in plan.changes:
        await dns.apply(domain, change)
    final = await dns.records(domain)
    _show("zone after the write", final)
    sent = [c.after for c in plan.changes if c.after is not None]
    if not all(any(_identity(r) == _identity(w) for r in final) for w in sent):
        print("Some records are missing in the zone. Check it by hand.")
        return 1
    print(f"Added {len(plan.changes)} record(s).")
    return 0


async def run(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    mail = MailserverSettings()
    step = DnsStepSettings()
    if mail.hostname == "localhost":
        print("Set MAILSERVER_HOSTNAME to this server's name first.")
        return 2
    if not step.provider:
        print("Set MAILSERVER_DNS_PROVIDER to the DNS platform of the zone, such as namecheap.")
        return 2
    hide_addresses()
    try:
        async with httpx.AsyncClient(timeout=30.0) as http:
            if args.backend == "stalwart":
                backend = Stalwart(http, StalwartSettings(), mail.account_quota_bytes)
                return await _step(args, backend, mail, step, http, None)
            engine = create_async_engine(
                AppSettings().database_url,  # pyright: ignore[reportCallIssue]  (values come from the environment)
                hide_parameters=True,
                pool_pre_ping=True,
            )
            try:
                maker = async_sessionmaker(engine, expire_on_commit=False)
                async with maker() as session:
                    backend = OwnBackend(session, mail)
                    return await _step(args, backend, mail, step, http, session)
            finally:
                await engine.dispose()
    except PlatformError as error:
        print(f"{error.platform} refused the call (status {error.http_status}, code {error.code}).")
    except (BackendError, DnsRefused) as error:
        print(str(error))
    except ValueError as error:
        print(str(error))
    return 1


def main(argv: list[str]) -> int:
    return asyncio.run(run(argv))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
