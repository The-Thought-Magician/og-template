"""The server's command line. It works on the database, so the server need not be running."""

import argparse
import json
import logging
import re
import uuid
from datetime import UTC, datetime
from types import FrameType

import httpx
import uvicorn
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud import moves, queues
from app.cloud.auth import Caller, add_key
from app.cloud.context import Context
from app.cloud.data import azure_keys
from app.cloud.errors import CloudError
from app.cloud.keys import (
    ALL_OPTIONS,
    KEY_OPTIONS,
    make_azure,
    make_azure_text,
    make_google,
    make_oracle,
    refused_flags,
)
from app.cloud.server import Signals, create_app
from app.cloud.topics import storage_auth
from app.config import Settings
from app.models import CloudKey, CloudMessage, CloudQueue, User
from app.platforms import connect
from app.platforms.ai_text import Writer
from app.platforms.email import Sender


class Server(uvicorn.Server):
    """Ends the long polls as soon as a stop is asked, so stopping takes no 20 seconds."""

    def __init__(self, config: uvicorn.Config, signals: Signals) -> None:
        super().__init__(config)
        self.signals = signals

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        self.signals.stop()
        super().handle_exit(sig, frame)


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="app.cloud")
    commands = top.add_subparsers(dest="command")
    commands.add_parser("serve", help="run the server (the default)")
    key = commands.add_parser("key", help="access keys").add_subparsers(dest="what", required=True)
    add = key.add_parser("add", help="make a key and show its secret once")
    add.add_argument("--cloud", choices=list(KEY_OPTIONS), default="amazon")
    add.add_argument("--queues", help="queue name prefix; '' is every queue, left out is none")
    add.add_argument("--groups", help="schedule group prefix, in the same way")
    add.add_argument("--secrets", help="secret name prefix, in the same way")
    add.add_argument(
        "--monitor", help="log group, namespace, metric and alarm prefix, the same way"
    )
    add.add_argument("--mail", help="From address prefix the key may send from; left out is none")
    add.add_argument("--ai", help="model name prefix the key may use; left out is none")
    add.add_argument("--ai-user", help="email of the app user whose AI limit pays for the key")
    add.add_argument("--dynamodb", help="DynamoDB table name prefix; left out is none")
    add.add_argument("--firestore", help="Firestore database name prefix, in the same way")
    add.add_argument("--bigtable", help="Bigtable table name prefix, in the same way")
    add.add_argument("--tables", help="Table Storage name prefix of an Azure --account")
    add.add_argument("--cosmos", help="Cosmos DB database prefix, for an Azure --account")
    add.add_argument("--nosql", help="Oracle NoSQL table name prefix, in the same way")
    add.add_argument("--sql", help="SQL service name prefix, in the same way (not for --account)")
    add.add_argument("--identity", help="identity name prefix, in the same way (not for Azure)")
    add.add_argument(
        "--functions", help="function name prefix (Lambda, Cloud Functions, Azure, Oracle, builds)"
    )
    add.add_argument("--cloudrun", help="Cloud Run service name prefix (Google only)")
    add.add_argument(
        "--containers", help="container name prefix (ECS, EC2, Azure containers, Oracle containers)"
    )
    add.add_argument("--vms", help="machine name prefix (Azure VMs, Compute Engine, OCI Compute)")
    add.add_argument(
        "--registry", help="image registry repository prefix (ECR, Artifact Registry, ACR, OCIR)"
    )
    add.add_argument(
        "--network",
        help=(
            "API gateway, load balancer, zone and certificate name prefix (not for Azure --account)"
        ),
    )
    add.add_argument("--account", help="an Azure storage account: its key, for Shared Key and SAS")
    add.add_argument("--id", help="use this key id (Amazon only)")
    add.add_argument("--secret", help="use this secret (Amazon only)")
    key.add_parser("list")
    remove = key.add_parser("remove")
    remove.add_argument("id")
    create = commands.add_parser("create", help="make a queue and print its address")
    create.add_argument("queue")
    create.add_argument("--dead-letters", help="the queue for messages that keep failing")
    create.add_argument("--attempts", type=int, default=5, help="tries before that")
    commands.add_parser("queues", help="list queues and how many messages each holds")
    peek = commands.add_parser("peek", help="show a queue's oldest messages without taking them")
    peek.add_argument("queue")
    peek.add_argument("--count", type=int, default=10)
    redrive = commands.add_parser("redrive", help="send a dead letter queue's messages back")
    redrive.add_argument("queue")
    redrive.add_argument("--to", help="another queue instead of where they came from")
    return top


def owner(session: AsyncSession, settings: Settings) -> Context:
    caller = Caller("owner", "", "")
    return Context(session, settings, caller, f"http://127.0.0.1:{settings.cloud_port}", now())


def now() -> datetime:
    return datetime.now(UTC)


async def keys(session: AsyncSession, settings: Settings, args: argparse.Namespace) -> None:
    if args.what == "add":
        if settings.cloud_secret is None:
            raise SystemExit("Set CLOUD_SECRET first.")
        await add_one(session, settings, args)
    elif args.what == "remove":
        await session.execute(delete(CloudKey).where(CloudKey.id == args.id))
    else:
        for key in await session.scalars(select(CloudKey).order_by(CloudKey.id)):
            print(
                f"{key.id}  queues={key.queue_prefix!r}  groups={key.group_prefix!r}"
                f"  cloud={key.cloud}  secrets={key.secret_prefix!r}  sql={key.sql_prefix!r}"
                f"  identity={key.identity_prefix!r}"
                f"  functions={key.function_prefix!r}  cloudrun={key.run_prefix!r}"
                f"  containers={key.container_prefix!r}  vms={key.vm_prefix!r}"
                f"  registry={key.registry_prefix!r}"
                f"  network={key.network_prefix!r}"
            )


async def add_one(session: AsyncSession, settings: Settings, args: argparse.Namespace) -> None:
    """Prints what the owner copies, once. Only the Amazon key keeps its secret readable."""
    if args.account:
        await add_azure_account(session, settings, args)
        return
    if args.tables is not None or args.cosmos is not None:
        raise SystemExit("--tables and --cosmos need --account, the Azure account they are for.")
    flags = refused_flags(args.cloud, {name: getattr(args, name) for name in ALL_OPTIONS})
    if flags:
        raise SystemExit(f"{', '.join(flags)} is not for {args.cloud} keys.")
    ai_user = await user_id_of(session, args.ai_user) if args.ai_user else None
    if args.cloud == "amazon":
        key_id, secret = await add_key(
            session,
            settings.cloud_secret.get_secret_value() if settings.cloud_secret else "",
            args.queues,
            args.groups,
            args.id,
            args.secret,
            args.secrets,
            args.monitor,
            mail_prefix=args.mail,
            ai_prefix=args.ai,
            ai_user_id=ai_user,
            table_prefix=args.dynamodb,
            sql_prefix=args.sql,
            identity_prefix=args.identity,
            function_prefix=args.functions,
            container_prefix=args.containers,
            registry_prefix=args.registry,
            network_prefix=args.network,
        )
        print(f"AWS_ACCESS_KEY_ID={key_id}")
        if args.secret is None:
            print(f"AWS_SECRET_ACCESS_KEY={secret}")
        return
    if args.cloud == "google":
        print(
            await make_google(
                session,
                settings,
                args.secrets,
                args.monitor,
                queues=args.queues,
                firestore=args.firestore,
                bigtable=args.bigtable,
                ai_prefix=args.ai,
                ai_user_id=ai_user,
                sql_prefix=args.sql,
                identity=args.identity,
                functions=args.functions,
                cloudrun=args.cloudrun,
                vms=args.vms,
                registry=args.registry,
                network=args.network,
            )
        )
    elif args.cloud == "azure":
        print(
            await make_azure(
                session,
                settings,
                args.secrets,
                args.monitor,
                queues=args.queues,
                sql_prefix=args.sql,
                functions=args.functions,
                containers=args.containers,
                vms=args.vms,
                registry=args.registry,
                network=args.network,
            )
        )
    elif args.cloud in ("azure-mail", "azure-ai"):
        text = await make_azure_text(
            session,
            settings,
            args.cloud,
            mail_prefix=args.mail,
            ai_prefix=args.ai,
            ai_user_id=ai_user,
        )
        print(text)
    else:
        print(
            await make_oracle(
                session,
                settings,
                args.secrets,
                args.queues,
                args.groups,
                args.monitor,
                mail_prefix=args.mail,
                ai_prefix=args.ai,
                ai_user_id=ai_user,
                nosql=args.nosql,
                sql_prefix=args.sql,
                identity=args.identity,
                functions=args.functions,
                containers=args.containers,
                vms=args.vms,
                registry=args.registry,
                network=args.network,
            )
        )


async def add_azure_account(
    session: AsyncSession, settings: Settings, args: argparse.Namespace
) -> None:
    """The keys of one Azure account: its storage key (with the queue prefix), Table Storage
    switched on for it, or a Cosmos DB key named after it. Each prints its text once."""
    if args.cloud != "azure" or not re.fullmatch(r"[a-z0-9]{3,24}", args.account):
        raise SystemExit("--account is for an Azure storage account, 3 to 24 lower-case letters.")
    if args.sql is not None:
        raise SystemExit("--sql is not for an Azure --account key.")
    if args.identity is not None:
        raise SystemExit("--identity is not for an Azure --account key.")
    for name in ("functions", "cloudrun", "containers", "vms", "registry", "network"):
        if getattr(args, name) is not None:
            raise SystemExit(f"--{name} is not for an Azure --account key.")
    if args.cosmos is not None:
        try:
            text = await azure_keys.make_cosmos(session, settings, args.account, args.cosmos)
        except ValueError as error:
            raise SystemExit(str(error)) from None
        print(f"AZURE_COSMOS_ACCOUNT={args.account}")
        print(f"AZURE_COSMOS_KEY={text}")
        return
    if args.tables is not None:
        try:
            text = await azure_keys.make_tables(session, settings, args.account, args.tables)
        except ValueError as error:
            raise SystemExit(str(error)) from None
        if text is not None:
            print(f"AZURE_STORAGE_ACCOUNT={args.account}")
            print(f"AZURE_STORAGE_KEY={text}")
        else:
            print("Table Storage is on for the account; its key is the one already shown.")
        return
    key = await storage_auth.make_key(session, settings, args.account, args.queues)
    print(f"AZURE_STORAGE_ACCOUNT={args.account}")
    print(f"AZURE_STORAGE_KEY={key}")


async def user_id_of(session: AsyncSession, email: str) -> uuid.UUID:
    """The id of the app user with this email. A key's AI limit is that user's."""
    found = await session.scalar(select(User.id).where(User.email == email.strip()))
    if found is None:
        raise SystemExit("No app user has that email.")
    return found


async def create(context: Context, name: str, dead: str | None, attempts: int) -> None:
    request: dict[str, object] = {"QueueName": name}
    if dead:
        await queues.create_queue(context, {"QueueName": dead})
        policy = {
            "deadLetterTargetArn": queues.arn(context.settings, dead),
            "maxReceiveCount": attempts,
        }
        request["Attributes"] = {"RedrivePolicy": json.dumps(policy)}
    print((await queues.create_queue(context, request))["QueueUrl"])


async def show_queues(context: Context) -> None:
    for queue in await context.session.scalars(select(CloudQueue).order_by(CloudQueue.name)):
        url = queues.url(context, queue.name)
        answer = await queues.get_queue_attributes(
            context, {"QueueUrl": url, "AttributeNames": ["All"]}
        )
        found = answer["Attributes"]
        print(
            f"{queue.name}  waiting={found['ApproximateNumberOfMessages']}"
            f"  in_flight={found['ApproximateNumberOfMessagesNotVisible']}"
            f"  delayed={found['ApproximateNumberOfMessagesDelayed']}"
        )


async def peek(context: Context, name: str, count: int) -> None:
    queue = await queues.by_name(context.session, name)
    if queue is None:
        raise queues.no_queue()
    rows = await context.session.scalars(
        select(CloudMessage)
        .where(CloudMessage.queue_id == queue.id)
        .order_by(CloudMessage.id)
        .limit(count)
    )
    for row in rows:
        source = (row.dead_letter_source or "").rpartition(":")[2] or "-"
        print(f"{row.message_id}  sent={row.sent_at:%Y-%m-%dT%H:%M:%SZ}  from={source}")
        print(f"  {row.body!r}")


async def redrive(context: Context, name: str, to: str | None) -> None:
    request = {"SourceArn": queues.arn(context.settings, name)}
    if to:
        request["DestinationArn"] = queues.arn(context.settings, to)
    await moves.start_message_move_task(context, request)
    print("Started. The running server moves the messages.")


async def serve(settings: Settings) -> None:
    app = create_app(settings)
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=settings.cloud_port,
        log_level="warning",
        access_log=False,
        # Azure's client sends tokens over https only.
        ssl_certfile=settings.cloud_tls_cert,
        ssl_keyfile=settings.cloud_tls_key,
    )
    async with httpx.AsyncClient() as http:
        # The app's own mail sender and AI provider, for the mail and AI calls. None where unset,
        # and those calls are then refused with a plain sentence.
        app.state.email = (
            connect("email", settings.email_provider, http, Sender)
            if settings.email_provider
            else None
        )
        app.state.writer = (
            connect("ai_text", settings.ai_text_provider, http, Writer)
            if settings.ai_text_provider
            else None
        )
        await Server(config, app.state.signals).serve()


async def main(argv: list[str]) -> int:
    args = parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = Settings()  # pyright: ignore[reportCallIssue]  (values come from the environment)
    if args.command in (None, "serve"):
        await serve(settings)
        return 0
    engine = create_async_engine(settings.database_url, hide_parameters=True)
    try:
        async with async_sessionmaker(engine).begin() as session:
            context = owner(session, settings)
            if args.command == "key":
                await keys(session, settings, args)
            elif args.command == "create":
                await create(context, args.queue, args.dead_letters, args.attempts)
            elif args.command == "queues":
                await show_queues(context)
            elif args.command == "peek":
                await peek(context, args.queue, args.count)
            else:
                await redrive(context, args.queue, args.to)
    except CloudError as error:
        print(error.message)
        return 1
    finally:
        await engine.dispose()
    return 0
