"""The server's command line. It works on the database, so the server need not be running."""

import argparse
import json
import logging
from datetime import UTC, datetime
from types import FrameType

import uvicorn
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud import moves, queues
from app.cloud.auth import Caller, add_key
from app.cloud.context import Context
from app.cloud.errors import CloudError
from app.cloud.keys import make_azure, make_google, make_oracle
from app.cloud.server import Signals, create_app
from app.config import Settings
from app.models import CloudKey, CloudMessage, CloudQueue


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
    add.add_argument("--cloud", choices=["amazon", "google", "azure", "oracle"], default="amazon")
    add.add_argument("--queues", help="queue name prefix; '' is every queue, left out is none")
    add.add_argument("--groups", help="schedule group prefix, in the same way")
    add.add_argument("--secrets", help="secret name prefix, in the same way")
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
                f"  cloud={key.cloud}  secrets={key.secret_prefix!r}"
            )


async def add_one(session: AsyncSession, settings: Settings, args: argparse.Namespace) -> None:
    """Prints what the owner copies, once. Only the Amazon key keeps its secret readable."""
    if args.cloud == "amazon":
        key_id, secret = await add_key(
            session,
            settings.cloud_secret.get_secret_value() if settings.cloud_secret else "",
            args.queues,
            args.groups,
            args.id,
            args.secret,
            args.secrets,
        )
        print(f"AWS_ACCESS_KEY_ID={key_id}")
        if args.secret is None:
            print(f"AWS_SECRET_ACCESS_KEY={secret}")
        return
    if args.id or args.secret or args.queues or args.groups:
        raise SystemExit("--id, --secret, --queues and --groups are for Amazon keys only.")
    if args.cloud == "google":
        print(await make_google(session, settings, args.secrets))
    elif args.cloud == "azure":
        print(await make_azure(session, settings, args.secrets))
    else:
        print(await make_oracle(session, settings, args.secrets))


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
