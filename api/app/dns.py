"""The owner's command for DNS records: `python -m app.dns`. DNS_PROVIDER picks the platform.

It prints the records of one name and type before and after. It writes only with --yes, and then
first prints the whole zone, so there is a copy of what was there.
"""

import argparse
import asyncio
import sys
from dataclasses import replace

import httpx

from app.platforms import PlatformError, PlatformSettings, connect
from app.platforms.dns import Change, Dns, DnsRefused, Record
from app.secrets import SecretError


class Settings(PlatformSettings):
    dns_provider: str | None = None


def _arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.dns", description="Change DNS records.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="print every record").add_argument("zone")
    for name in ("add", "change", "remove"):
        command = commands.add_parser(name, help=f"{name} one record")
        command.add_argument("zone", help="such as example.com")
        command.add_argument("name", help="such as www, or @ for the zone itself")
        command.add_argument("type", type=str.upper)
        command.add_argument("value")
        command.add_argument("--priority", type=int, help="for MX")
        command.add_argument("--yes", action="store_true", help="apply the plan")
        if name != "remove":
            command.add_argument("--ttl", type=int, help="in seconds")
        if name == "change":
            command.add_argument("--to", required=True, help="the new value")
    return parser.parse_args(argv)


def _line(record: Record) -> str:
    extra = [f"TTL {record.ttl}"] if record.ttl is not None else []
    if record.priority is not None:
        extra.append(f"priority {record.priority}")
    note = f" ({', '.join(extra)})" if extra else ""
    return f"{record.name} {record.type} {record.value}{note}"


def _change(args: argparse.Namespace, records: list[Record]) -> Change:
    name, kind = args.name.lower(), args.type
    if args.command == "add":
        return Change(None, Record(name, kind, args.value, args.ttl, args.priority))
    found = [r for r in records if (r.name, r.type, r.value) == (name, kind, args.value)]
    # For a change, --priority is the new one, unless it is needed to say which record.
    if len(found) > 1 and args.priority is not None:
        found = [r for r in found if r.priority == args.priority]
    if not found:
        raise DnsRefused("There is no such record. `list` shows each value as it is written.")
    if len(found) > 1:
        raise DnsRefused("Several records have that value. Say which with --priority.")
    before = found[0]
    if args.command == "remove":
        return Change(before, None)
    after = replace(before, value=args.to, ttl=args.ttl or before.ttl)
    if args.priority is not None:
        after = replace(after, priority=args.priority)
    return Change(before, after)


def _plan(dns: Dns, records: list[Record], change: Change) -> None:
    subject = change.record
    before = [r for r in records if (r.name, r.type) == (subject.name, subject.type)]
    after = [change.after if r == change.before else r for r in before]
    if change.before is None:
        after.append(change.after)
    kept = [r for r in after if r]
    if dns.shared_ttl and change.after and change.after.ttl:
        kept = [replace(r, ttl=change.after.ttl) for r in kept]
    for title, rows in (("Before:", before), ("After:", kept)):
        print(title)
        for record in rows:
            print(f"  {_line(record)}")
        if not rows:
            print("  no records")


async def _do(args: argparse.Namespace, dns: Dns) -> None:
    records = await dns.records(args.zone)
    if args.command == "list":
        for record in records:
            print(_line(record))
        return
    change = _change(args, records)
    _plan(dns, records, change)
    if not args.yes:
        print("Nothing was changed. Add --yes to apply.")
        return
    print("The zone before this change:")
    for record in records:
        print(f"  {_line(record)}")
    await dns.apply(args.zone, change)
    print("Done.")


async def run(argv: list[str], http: httpx.AsyncClient) -> int:
    args = _arguments(argv)
    try:
        provider = Settings.read().dns_provider
        if not provider:
            raise ValueError("Set DNS_PROVIDER to a file name in app/platforms/dns/.")
        await _do(args, connect("dns", provider, http, Dns))
    except (DnsRefused, SecretError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    except PlatformError as error:
        status = f": HTTP {error.http_status}" if error.http_status else ""
        code = f" {error.code}" if error.code else ""
        print(f"{error.platform} failed{status}{code}", file=sys.stderr)
        return 1
    return 0


async def _main() -> int:
    async with httpx.AsyncClient(timeout=30) as http:
        return await run(sys.argv[1:], http)


def main() -> None:
    sys.exit(asyncio.run(_main()))


if __name__ == "__main__":
    main()
