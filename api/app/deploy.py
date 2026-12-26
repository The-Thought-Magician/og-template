"""The owner's command for deploys: `python -m app.deploy`. DEPLOYS_PROVIDER picks the platform.

`start` and `rollback` print the plan and change nothing without --yes.
"""

import argparse

import httpx

from app.owner import Refused, approved, guard, platform, start
from app.platforms import PlatformSettings
from app.platforms.deploys import Deployer, Deployment, OneWay, Planner, Rollbacker


class Settings(PlatformSettings):
    deploys_provider: str | None = None


def _arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.deploy", description="Deploy the app.")
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("start", help="deploy a commit or an image")
    new.add_argument("ref", help="a commit or an image, as the platform takes")
    new.add_argument("--one-way", action="store_true", help="allow a migration with no way back")
    commands.add_parser("state", help="say how a deploy is doing").add_argument("id")
    back = commands.add_parser("rollback", help="go back to an earlier deploy")
    back.add_argument("id")
    for command in (new, back):
        command.add_argument("--yes", action="store_true", help="apply the plan")
    return parser.parse_args(argv)


def _show(found: Deployment) -> None:
    print(f"{found.id}: {found.state}")
    if found.state == "failed":
        raise Refused("The deploy failed.")


async def _do(args: argparse.Namespace, http: httpx.AsyncClient) -> None:
    name = Settings.read().deploys_provider
    deployer = platform("deploys", name, http, Deployer)
    if args.command == "state":
        _show(await deployer.state(args.id))
    elif args.command == "rollback":
        if not isinstance(deployer, Rollbacker):
            raise Refused(f"{name} cannot go back to an earlier deploy from here.")
        print(f"Plan: make the deploy {args.id} live again on {name}.")
        if approved(args.yes):
            _show(await deployer.rollback(args.id))
    else:
        if isinstance(deployer, OneWay):
            deployer.one_way = args.one_way
        print(f"Plan: deploy the {deployer.takes} {args.ref} on {name}.")
        if isinstance(deployer, Planner):
            print("\n".join(await deployer.plan(args.ref)))
        if approved(args.yes):
            _show(await deployer.start(args.ref))


async def run(argv: list[str], http: httpx.AsyncClient) -> int:
    return await guard(_do(_arguments(argv), http))


def main() -> None:
    start(run)


if __name__ == "__main__":
    main()
