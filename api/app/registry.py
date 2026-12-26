"""The owner's command for images: `python -m app.registry tags REPOSITORY`.

REGISTRIES_PROVIDER picks the registry. It only reads.
"""

import argparse

import httpx

from app.owner import guard, platform, start
from app.platforms import PlatformSettings
from app.platforms.registries import Registry


class Settings(PlatformSettings):
    registries_provider: str | None = None


def _arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.registry", description="Read a registry.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("tags", help="list the tags of an image").add_argument("repository")
    return parser.parse_args(argv)


async def _do(args: argparse.Namespace, http: httpx.AsyncClient) -> None:
    registry = platform("registries", Settings.read().registries_provider, http, Registry)
    for tag in await registry.tags(args.repository):
        print(tag)


async def run(argv: list[str], http: httpx.AsyncClient) -> int:
    return await guard(_do(_arguments(argv), http))


def main() -> None:
    start(run)


if __name__ == "__main__":
    main()
