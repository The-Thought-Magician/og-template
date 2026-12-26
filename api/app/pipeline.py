"""The owner's command for CI runs: `python -m app.pipeline`. PIPELINES_PROVIDER picks the platform.

`start` prints the plan and changes nothing without --yes.
"""

import argparse

import httpx

from app.owner import Refused, approved, guard, platform, start
from app.platforms import PlatformSettings
from app.platforms.pipelines import Ci, Run


class Settings(PlatformSettings):
    pipelines_provider: str | None = None


def _arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.pipeline", description="Run CI.")
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("start", help="start a run for a branch")
    new.add_argument("branch")
    new.add_argument("--yes", action="store_true", help="apply the plan")
    commands.add_parser("state", help="say how a run is doing").add_argument("id")
    return parser.parse_args(argv)


def _show(found: Run) -> None:
    print(f"{found.id}: {found.state}")
    if found.state == "failed":
        raise Refused("The run failed.")


async def _do(args: argparse.Namespace, http: httpx.AsyncClient) -> None:
    name = Settings.read().pipelines_provider
    ci = platform("pipelines", name, http, Ci)
    if args.command == "state":
        _show(await ci.state(args.id))
        return
    print(f"Plan: start a run for the branch {args.branch} on {name}.")
    if approved(args.yes):
        _show(await ci.start(args.branch))


async def run(argv: list[str], http: httpx.AsyncClient) -> int:
    return await guard(_do(_arguments(argv), http))


def main() -> None:
    start(run)


if __name__ == "__main__":
    main()
