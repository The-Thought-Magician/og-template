"""The owner's command line for the mail server: domains, mailboxes, aliases and app passwords.

    python -m app.mailserver domain add example.com
    python -m app.mailserver domain records example.com
    python -m app.mailserver account add me@example.com --password-stdin
    python -m app.mailserver account quota me@example.com 2G
    python -m app.mailserver app-password add me@example.com "Phone mail"

Passwords are read from the terminal without echo, or from stdin with --password-stdin. A new
app password is printed once; only its hash is kept. Removals need --yes. Exit code 0 is success,
1 is a refused action (the message says why), and 2 is a bad command line.
"""

import argparse
import asyncio
import getpass
import re
import sys
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import Settings
from app.mailserver import accounts, domains
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailAccount, MailAlias, MailAppPassword, MailDomain

SIZE = re.compile(r"([0-9]+)([KMGT]?)", re.IGNORECASE)
UNITS = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


def parse_size(text: str) -> int:
    """A size such as 500M or 2G, in bytes. A plain number is bytes."""
    match = SIZE.fullmatch(text.strip())
    if match is None or int(match.group(1)) <= 0:
        raise ValueError("the size is a number with an optional K, M, G or T")
    return int(match.group(1)) * UNITS[match.group(2).upper()]


def _password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("Password: ")
    if getpass.getpass("Again: ") != first:
        raise accounts.AccountError("the two passwords do not match")
    return first


def _engine() -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    settings = Settings()  # pyright: ignore[reportCallIssue]  (values come from the environment)
    engine = create_async_engine(settings.database_url, hide_parameters=True, pool_pre_ping=True)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _account(db: AsyncSession, address: str) -> MailAccount:
    account = await accounts.account_for(db, accounts.parse_address(address))
    if account is None:
        raise accounts.AccountError("there is no mailbox with that address")
    return account


async def _domain(db: AsyncSession, name: str) -> MailDomain:
    row = await accounts.domain_row(db, name)
    if row is None:
        raise accounts.AccountError("this server does not take mail for that domain")
    return row


async def domain_command(
    args: argparse.Namespace, db: AsyncSession, settings: MailserverSettings
) -> None:
    if args.action == "add":
        if settings.key_secret is None:
            raise accounts.AccountError(
                "set MAILSERVER_KEY_SECRET first, so the DKIM key can be kept"
            )
        row = await accounts.add_domain(db, args.name)
        await domains.ensure_key(db, row, settings.key_secret.get_secret_value())
        print(f"added {row.name}; its DKIM key is made")
    elif args.action == "list":
        rows = await db.scalars(select(MailDomain).order_by(MailDomain.name))
        for row in rows:
            print(f"{row.name}\t{'enabled' if row.enabled else 'disabled'}")
    elif args.action in ("enable", "disable"):
        row = await _domain(db, args.name)
        row.enabled = args.action == "enable"
        print(f"{row.name} is {args.action}d")
    elif args.action == "records":
        row = await _domain(db, args.name)
        now = datetime.now(UTC)
        records = domains.expected_records(
            settings.hostname, row.name, row.dkim_selector, row.dkim_public, now
        )
        for name, values in records.items():
            for value in values:
                print(f"{name}\t{value}")
    else:
        if not args.yes:
            raise accounts.AccountError("add --yes to remove the domain and all its mailboxes")
        row = await _domain(db, args.name)
        await db.delete(row)
        print(f"removed {row.name}")


async def account_command(
    args: argparse.Namespace, db: AsyncSession, settings: MailserverSettings
) -> None:
    if args.action == "add":
        password = _password(args.password_stdin)
        await accounts.create_account(db, args.address, password, settings)
        print(f"added {args.address}; its folders are made")
    elif args.action == "list":
        query = select(MailAccount.local_part, MailAccount.enabled, MailDomain.name).join(
            MailDomain, MailDomain.id == MailAccount.domain_id
        )
        if args.domain:
            query = query.where(MailDomain.name == args.domain.lower())
        for local, enabled, domain in await db.execute(
            query.order_by(MailDomain.name, MailAccount.local_part)
        ):
            print(f"{local}@{domain}\t{'enabled' if enabled else 'disabled'}")
    elif args.action == "password":
        account = await _account(db, args.address)
        await accounts.set_password(db, account, _password(args.password_stdin))
        print("the password is changed")
    elif args.action in ("enable", "disable"):
        account = await _account(db, args.address)
        account.enabled = args.action == "enable"
        print(f"{args.address} is {args.action}d")
    elif args.action == "quota":
        account = await _account(db, args.address)
        size = parse_size(args.size)
        if size < account.used_bytes:
            raise accounts.AccountError("the quota is below what the mailbox already holds")
        account.quota_bytes = size
        print(f"the quota of {args.address} is {size} bytes")
    else:
        if not args.yes:
            raise accounts.AccountError("add --yes to remove the mailbox and its messages")
        account = await _account(db, args.address)
        await db.delete(account)
        print(f"removed {args.address}")


async def alias_command(args: argparse.Namespace, db: AsyncSession) -> None:
    if args.action == "add":
        await accounts.create_alias(db, args.address, args.target)
        print(f"{args.address} now passes mail to {args.target}")
    elif args.action == "list":
        query = select(MailAlias.local_part, MailAlias.target, MailDomain.name).join(
            MailDomain, MailDomain.id == MailAlias.domain_id
        )
        if args.domain:
            query = query.where(MailDomain.name == args.domain.lower())
        for local, target, domain in await db.execute(
            query.order_by(MailDomain.name, MailAlias.local_part)
        ):
            print(f"{local}@{domain}\t{target}")
    else:
        if not args.yes:
            raise accounts.AccountError("add --yes to remove the alias")
        address = accounts.parse_address(args.address)
        row = await accounts.alias_for(db, address)
        if row is None:
            raise accounts.AccountError("there is no alias with that address")
        await db.delete(row)
        print(f"removed the alias {args.address}")


async def app_password_command(args: argparse.Namespace, db: AsyncSession) -> None:
    account = await _account(db, args.address)
    if args.action == "add":
        secret = await accounts.create_app_password(db, account, args.label)
        print("copy this app password now, it is not shown again:")
        print(secret)
    elif args.action == "list":
        rows = await db.scalars(
            select(MailAppPassword)
            .where(MailAppPassword.account_id == account.id)
            .order_by(MailAppPassword.created_at)
        )
        for row in rows:
            state = "revoked" if row.revoked_at else "active"
            print(f"{row.id}\t{row.label}\t{state}\tlast used {row.last_used_at or 'never'}")
    else:
        if not args.yes:
            raise accounts.AccountError("add --yes to revoke the app password")
        await accounts.revoke_app_password(db, account, args.id, datetime.now(UTC))
        print("the app password is revoked")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.mailserver", description=(__doc__ or "").split("\n")[0]
    )
    groups = parser.add_subparsers(dest="group", required=True)

    domain = groups.add_parser("domain", help="the domains that this server takes mail for")
    actions = domain.add_subparsers(dest="action", required=True)
    actions.add_parser("add").add_argument("name")
    actions.add_parser("list")
    for action in ("enable", "disable", "records"):
        actions.add_parser(action).add_argument("name")
    remove = actions.add_parser("remove")
    remove.add_argument("name")
    remove.add_argument("--yes", action="store_true")

    account = groups.add_parser("account", help="mailboxes")
    actions = account.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add")
    add.add_argument("address")
    add.add_argument("--password-stdin", action="store_true")
    listing = actions.add_parser("list")
    listing.add_argument("domain", nargs="?")
    password = actions.add_parser("password")
    password.add_argument("address")
    password.add_argument("--password-stdin", action="store_true")
    for action in ("enable", "disable"):
        actions.add_parser(action).add_argument("address")
    quota = actions.add_parser("quota")
    quota.add_argument("address")
    quota.add_argument("size", help="such as 500M or 2G")
    remove = actions.add_parser("remove")
    remove.add_argument("address")
    remove.add_argument("--yes", action="store_true")

    alias = groups.add_parser("alias", help="addresses that pass mail on")
    actions = alias.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add")
    add.add_argument("address")
    add.add_argument("target")
    listing = actions.add_parser("list")
    listing.add_argument("domain", nargs="?")
    remove = actions.add_parser("remove")
    remove.add_argument("address")
    remove.add_argument("--yes", action="store_true")

    app = groups.add_parser("app-password", help="passwords for one app")
    actions = app.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add")
    add.add_argument("address")
    add.add_argument("label")
    actions.add_parser("list").add_argument("address")
    revoke = actions.add_parser("revoke")
    revoke.add_argument("address")
    revoke.add_argument("id")
    revoke.add_argument("--yes", action="store_true")
    return parser


async def run(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    settings = MailserverSettings()
    engine, sessions = _engine()
    try:
        async with sessions() as db:
            async with db.begin():
                if args.group == "domain":
                    await domain_command(args, db, settings)
                elif args.group == "account":
                    await account_command(args, db, settings)
                elif args.group == "alias":
                    await alias_command(args, db)
                else:
                    await app_password_command(args, db)
        return 0
    except (accounts.AccountError, domains.DomainError, ValueError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()


def main(argv: list[str]) -> int:
    return asyncio.run(run(argv))
