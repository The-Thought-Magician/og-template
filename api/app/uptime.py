"""The owner's command for address checks: `python -m app.uptime`. UPTIME_PROVIDER picks who checks.

`create` and `remove` print the plan and change nothing without --yes.
"""

import argparse

import httpx

from app.owner import Refused, approved, guard, platform, start
from app.platforms import PlatformSettings
from app.platforms.uptime import Monitor


class Settings(PlatformSettings):
    uptime_provider: str | None = None


def _arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.uptime", description="Watch addresses.")
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("create", help="watch an address")
    new.add_argument("url")
    new.add_argument("name")
    commands.add_parser("list", help="show the checks")
    gone = commands.add_parser("remove", help="stop a check")
    gone.add_argument("id")
    for command in (new, gone):
        command.add_argument("--yes", action="store_true", help="apply the plan")
    return parser.parse_args(argv)


def _watchable(value: str) -> bool:
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL:
        return False
    if url.userinfo or not url.host:
        return False
    return url.scheme == "https" or (
        url.scheme == "http" and url.host in ("localhost", "127.0.0.1")
    )


async def _do(args: argparse.Namespace, http: httpx.AsyncClient) -> None:
    name = Settings.read().uptime_provider
    monitor = platform("uptime", name, http, Monitor)
    words = {True: "up", False: "down", None: "unknown"}
    if args.command == "list":
        for check in await monitor.checks():
            print(f"{check.id}  {words[check.up]}  {check.name}  {check.url}")
    elif args.command == "remove":
        print(f"Plan: remove the check {args.id} on {name}.")
        if approved(args.yes):
            await monitor.remove(args.id)
            print("Removed.")
    else:
        if not _watchable(args.url):
            raise Refused("Give an https address without a user name, or one on localhost.")
        print(f"Plan: watch {args.url} as {args.name!r} on {name}.")
        if approved(args.yes):
            print(f"Created the check {await monitor.create(args.url, args.name)}.")


async def run(argv: list[str], http: httpx.AsyncClient) -> int:
    return await guard(_do(_arguments(argv), http))


def main() -> None:
    start(run)


if __name__ == "__main__":
    main()
