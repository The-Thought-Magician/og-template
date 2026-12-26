"""The owner's command for the cache: `python -m app.cdn purge URL...`. CDN_PROVIDER picks the CDN.

It prints the plan and removes nothing without --yes.
"""

import argparse

import httpx

from app.owner import Refused, approved, guard, platform, start
from app.platforms import PlatformSettings
from app.platforms.cdn import Purger


class Settings(PlatformSettings):
    cdn_provider: str | None = None


def _arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.cdn", description="Manage the cache.")
    commands = parser.add_subparsers(dest="command", required=True)
    purge = commands.add_parser("purge", help="remove addresses from the cache")
    purge.add_argument("urls", nargs="+", metavar="url")
    purge.add_argument("--yes", action="store_true", help="apply the plan")
    return parser.parse_args(argv)


async def _do(args: argparse.Namespace, http: httpx.AsyncClient) -> None:
    name = Settings.read().cdn_provider
    purger = platform("cdn", name, http, Purger)
    if not all(url.startswith("https://") for url in args.urls):
        raise Refused("Give full addresses that start with https://.")
    print(f"Plan: remove these from the cache on {name}:", *args.urls, sep="\n")
    if approved(args.yes):
        await purger.purge(args.urls)
        print("The CDN accepted the request.")


async def run(argv: list[str], http: httpx.AsyncClient) -> int:
    return await guard(_do(_arguments(argv), http))


def main() -> None:
    start(run)


if __name__ == "__main__":
    main()
