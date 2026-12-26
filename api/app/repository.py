"""The owner's command for code: `python -m app.repository latest BRANCH`.

REPOSITORIES_PROVIDER picks the host. It only reads.
"""

import argparse

import httpx

from app.owner import guard, platform, start
from app.platforms import PlatformSettings
from app.platforms.repositories import Repository


class Settings(PlatformSettings):
    repositories_provider: str | None = None


def _arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.repository", description="Read a repo.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("latest", help="the latest commit of a branch").add_argument("branch")
    return parser.parse_args(argv)


async def _do(args: argparse.Namespace, http: httpx.AsyncClient) -> None:
    name = Settings.read().repositories_provider
    repository = platform("repositories", name, http, Repository)
    print(await repository.latest_commit(args.branch))


async def run(argv: list[str], http: httpx.AsyncClient) -> int:
    return await guard(_do(_arguments(argv), http))


def main() -> None:
    start(run)


if __name__ == "__main__":
    main()
