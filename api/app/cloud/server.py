"""The HTTP server: checks each request's signature and runs the operation.

Long polls wait for a Postgres notification, so an idle poll costs no database query.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Hashable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from urllib.parse import parse_qsl, unquote
from uuid import uuid4

import httpx
import psycopg
from fastapi import FastAPI, Request, Response
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud import (
    delivery,
    google_hosts,
    messages,
    moves,
    query,
    queues,
    schedules,
    secret_store,
)
from app.cloud import grpc as cloud_grpc
from app.cloud import network as cloud_network
from app.cloud import sql as cloud_sql
from app.cloud.auth import Caller, authenticate
from app.cloud.bus import listener as bus_listener
from app.cloud.bus.admin import Admin, delete_idle
from app.cloud.bus.broker import Broker
from app.cloud.compute import claims as compute_claims
from app.cloud.compute import grpc_google as compute_grpc
from app.cloud.compute import grpc_google_build as build_grpc
from app.cloud.compute import grpc_google_functions as functions_grpc
from app.cloud.compute import grpc_google_registry as registry_grpc
from app.cloud.compute import running as compute_running
from app.cloud.compute import serve as serve_compute
from app.cloud.context import WORK_CHANNEL, Context
from app.cloud.data import claims as data_claims
from app.cloud.data import serve as serve_data
from app.cloud.data import sweep as sweep_data
from app.cloud.errors import CloudError, invalid, validation
from app.cloud.grpc import bigtable as bigtable_grpc
from app.cloud.grpc import firestore as firestore_grpc
from app.cloud.grpc import operations as operations_grpc
from app.cloud.identity import claims as identity_claims
from app.cloud.identity import expire as expire_identities
from app.cloud.identity import serve as serve_identity
from app.cloud.mailai import Options as MailaiOptions
from app.cloud.mailai import claims as mailai_claims
from app.cloud.mailai import expire as mailai_expire
from app.cloud.mailai import serve as mailai_serve
from app.cloud.mailai.settings_azure import AzureMailaiSettings
from app.cloud.mailai.settings_google import GoogleAiSettings
from app.cloud.mailai.settings_oracle import OracleMailaiSettings
from app.cloud.monitor import claims as monitor_claims
from app.cloud.monitor import expire as monitor_expire
from app.cloud.monitor import grpc_handlers as monitor_grpc_handlers
from app.cloud.monitor import serve as serve_monitor
from app.cloud.monitor import tick as monitor_tick
from app.cloud.network import authority as network_authority
from app.cloud.network import grpc_google as network_grpc
from app.cloud.params import Params
from app.cloud.secrets import claims as secret_claims
from app.cloud.secrets import purge_versions as purge_secret_versions
from app.cloud.secrets import serve as serve_secret
from app.cloud.topics import claims as topic_claims
from app.cloud.topics import duplicates as topic_duplicates
from app.cloud.topics import feeds as topic_feeds
from app.cloud.topics import google_subs as topic_google_subs
from app.cloud.topics import push as topic_push
from app.cloud.topics import serve as serve_topic
from app.cloud.topics.waiting import feed_key
from app.config import Settings
from app.models import CloudQueue

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
Operation = Callable[[Context, Params], Awaitable[dict[str, Any]]]
# The largest batch with every character escaped is under this.
MAX_REQUEST = 8 * 1024 * 1024
# The delivery loop looks again this often even without a notification, in case the clock moved.
IDLE = 30.0
EXPIRE_EVERY = timedelta(seconds=60)
# How often the network part publishes its routing and zones, while one of its switches is on.
NETWORK_EVERY = timedelta(seconds=5)
JSON_TYPE = "application/x-amz-json-1.0"
XML_TYPE = "text/xml"

SQS: dict[str, Operation] = {
    "AddPermission": queues.no_permissions,
    "CancelMessageMoveTask": moves.cancel_message_move_task,
    "ChangeMessageVisibility": messages.change_message_visibility,
    "ChangeMessageVisibilityBatch": messages.change_message_visibility_batch,
    "CreateQueue": queues.create_queue,
    "DeleteMessage": messages.delete_message,
    "DeleteMessageBatch": messages.delete_message_batch,
    "DeleteQueue": queues.delete_queue,
    "GetQueueAttributes": queues.get_queue_attributes,
    "GetQueueUrl": queues.get_queue_url,
    "ListDeadLetterSourceQueues": queues.list_dead_letter_source_queues,
    "ListMessageMoveTasks": moves.list_message_move_tasks,
    "ListQueueTags": queues.list_queue_tags,
    "ListQueues": queues.list_queues,
    "PurgeQueue": queues.purge_queue,
    "RemovePermission": queues.no_permissions,
    "SendMessage": messages.send_message,
    "SendMessageBatch": messages.send_message_batch,
    "SetQueueAttributes": queues.set_queue_attributes,
    "StartMessageMoveTask": moves.start_message_move_task,
    "TagQueue": queues.tag_queue,
    "UntagQueue": queues.untag_queue,
}
SCHEDULER: dict[tuple[str, str, bool], Operation] = {
    ("POST", "schedules", True): schedules.create_schedule,
    ("GET", "schedules", True): schedules.get_schedule,
    ("PUT", "schedules", True): schedules.update_schedule,
    ("DELETE", "schedules", True): schedules.delete_schedule,
    ("GET", "schedules", False): schedules.list_schedules,
    ("POST", "schedule-groups", True): schedules.create_schedule_group,
    ("GET", "schedule-groups", True): schedules.get_schedule_group,
    ("DELETE", "schedule-groups", True): schedules.delete_schedule_group,
    ("GET", "schedule-groups", False): schedules.list_schedule_groups,
    ("GET", "tags", True): schedules.list_tags_for_resource,
    ("POST", "tags", True): schedules.tag_resource,
    ("DELETE", "tags", True): schedules.untag_resource,
}


@dataclass(frozen=True)
class Service:
    """One cloud service of this server: `claims` says whether a request is its own, and `serve`
    answers it. Two services may claim one path (the SQL part and Secret Manager share the
    locations paths): then `serve` gives None for a call that is not its own, and the next claimant
    answers. tests/cloud/test_services_claims.py holds a sample request of every part of every
    service against all of the claims."""

    name: str
    claims: Callable[[str, str, Mapping[str, str]], bool]
    serve: Callable[[Request, str], Awaitable[Response | None]]


class Signals:
    """Wakes the long polls of a queue, and the delivery loop."""

    def __init__(self) -> None:
        self.waiting: dict[Hashable, set[asyncio.Event]] = {}
        self.work = asyncio.Event()
        self.stopping = asyncio.Event()

    @contextmanager
    def watch(self, queue_id: Hashable) -> Iterator[asyncio.Event]:
        event = asyncio.Event()
        self.waiting.setdefault(queue_id, set()).add(event)
        try:
            yield event
        finally:
            self.waiting[queue_id].discard(event)
            if not self.waiting[queue_id]:
                del self.waiting[queue_id]

    def wake(self, queue_id: Hashable) -> None:
        for event in self.waiting.get(queue_id, ()):
            event.set()

    def wake_all(self) -> None:
        self.work.set()
        for queue_id in list(self.waiting):
            self.wake(queue_id)

    def stop(self) -> None:
        self.stopping.set()
        self.wake_all()


async def listen(url: str, signals: Signals, ready: asyncio.Event) -> None:
    """One connection that hears every change and tells whoever waits."""
    address = make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)
    while True:
        try:
            async with await psycopg.AsyncConnection.connect(address, autocommit=True) as heard:
                await heard.execute(f"LISTEN {messages.CHANNEL}")
                await heard.execute(f"LISTEN {WORK_CHANNEL}")
                await heard.execute(f"LISTEN {topic_feeds.FEED_CHANNEL}")
                ready.set()
                # What happened while nothing listened is unknown, so everyone looks again.
                signals.wake_all()
                async for notice in heard.notifies():
                    if notice.channel == WORK_CHANNEL:
                        signals.work.set()
                    elif notice.channel == topic_feeds.FEED_CHANNEL:
                        signals.wake(feed_key(int(notice.payload)))
                    else:
                        signals.wake(int(notice.payload))
        except (psycopg.Error, OSError) as error:
            log.error("listening failed: %s", type(error).__name__)
            await asyncio.sleep(1)


# A failed step is tried again after this long.
RETRY = timedelta(seconds=1)
# The removals of expired rows, run every EXPIRE_EVERY. Each has its own transaction.
SWEEPS: tuple[Callable[[AsyncSession, datetime], Awaitable[object]], ...] = (
    messages.expire,
    topic_feeds.expire,
    mailai_expire,
    topic_google_subs.expire_due,
    topic_duplicates.expire,
    secret_store.purge,
    purge_secret_versions,
    sweep_data,
    expire_identities,
)


async def _step(name: str, work: Awaitable[object]) -> datetime | None:
    """One step of the loop, and its next due time when it gives one. A failure is logged, and the
    step is tried again in a second; the other steps run either way."""
    try:
        result = await work
    except Exception as error:  # The database is away, or a bad row.
        log.error("%s failed: %s", name, type(error).__name__)
        return datetime.now(UTC) + RETRY
    return result if isinstance(result, datetime) else None


async def _move_tasks(sessions: Sessions, settings: Settings, now: datetime) -> datetime | None:
    async with sessions.begin() as session:
        return await moves.run(session, settings, now)


async def _sweep_all(sessions: Sessions, now: datetime) -> None:
    """Runs the removals one by one, so that a failing one does not stop the rest."""
    for sweep in SWEEPS:
        try:
            async with sessions.begin() as session:
                await sweep(session, now)
        except Exception as error:
            log.error("%s failed: %s", sweep.__name__, type(error).__name__)


async def background(
    sessions: Sessions,
    settings: Settings,
    signals: Signals,
    pushes: topic_push.Sender,
    network_state: cloud_network.Network | None = None,
) -> None:
    """Fires schedules, runs move tasks, sends the pushes that are due, removes expired
    messages, and deletes the Service Bus entities idle past their time. The pushes run beside
    the loop, so it does not wait for them."""
    expire_at = datetime.min.replace(tzinfo=UTC)
    network_at = datetime.min.replace(tzinfo=UTC)
    while not signals.stopping.is_set():
        signals.work.clear()
        now = datetime.now(UTC)
        # Each step is isolated: one that fails is logged and tried again soon, and the others run.
        due = [
            await _step("deliveries", delivery.tick(sessions, settings, now)),
            await _step("pushes", pushes.tick(now)),
            await _step("monitor", monitor_tick(sessions, settings, now)),
            await _step("move tasks", _move_tasks(sessions, settings, now)),
        ]
        if network_state is not None and (
            cloud_network.proxy_enabled() or network_state.dns is not None
        ):
            if now >= network_at:
                await _step("network", cloud_network.tick(sessions, settings, network_state))
                network_at = now + NETWORK_EVERY
            due.append(network_at)
        if now >= expire_at:
            await _sweep_all(sessions, now)
            await _step("monitor expiry", monitor_expire(sessions, now))
            # The timer moves on before the bus entities are looked at, so a failing one is not
            # retried every second; it is tried again a minute later.
            expire_at = now + EXPIRE_EVERY
            await _step("idle bus entities", delete_idle(sessions, now))
        left = [(when - datetime.now(UTC)).total_seconds() for when in due if when]
        wait = max(0.0, min([IDLE, *left]))
        try:
            await asyncio.wait_for(signals.work.wait(), wait)
        except TimeoutError:
            pass


async def receive(
    sessions: Sessions,
    settings: Settings,
    signals: Signals,
    caller: Caller,
    base_url: str,
    request: Params,
    gone: Callable[[], Awaitable[bool]],
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    async with sessions() as session:
        context = Context(session, settings, caller, base_url, datetime.now(UTC))
        wanted = await messages.read_receive(context, request)
    deadline = loop.time() + wanted.wait
    queue_id = wanted.queue.id
    # Watched before the first look, so nothing sent in between is missed.
    with signals.watch(queue_id) as woken:
        while True:
            woken.clear()
            async with sessions.begin() as session:
                now = datetime.now(UTC)
                context = Context(session, settings, caller, base_url, now)
                queue = await session.get(CloudQueue, queue_id)
                if queue is None:
                    return {}
                found = await messages.take(context, wanted)
                following = None
                if not found:
                    following = await messages.next_visible(session, queue_id, now)
            left = deadline - loop.time()
            if found:
                return {"Messages": found}
            if left <= 0 or signals.stopping.is_set():
                return {}
            if following:
                left = min(left, max(0.0, (following - datetime.now(UTC)).total_seconds()))
            try:
                await asyncio.wait_for(woken.wait(), left)
            except TimeoutError:
                pass
            # A caller who hung up must not get messages hidden from the others.
            if await gone():
                return {}


async def _body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_REQUEST:
            raise CloudError("RequestEntityTooLarge", "The request is too large.")
    return bytes(body)


def _json_body(body: bytes, error: Callable[[str], CloudError]) -> dict[str, Any]:
    try:
        loaded: object = json.loads(body or b"{}")
    except ValueError:
        loaded = None
    if not isinstance(loaded, dict):
        raise error("The request body is not a JSON object.")
    return cast("dict[str, Any]", loaded)


def services(
    sessions: Sessions, settings: Settings, signals: Signals, mailai_options: MailaiOptions
) -> tuple[Service, ...]:
    """The cloud services of this server, in the order they are asked. Their claims overlap only
    where `Service` says so, and the test lists every overlap."""
    return (
        Service(
            "mailai",
            mailai_claims,
            lambda http, rid: mailai_serve(
                http,
                rid,
                sessions,
                settings,
                http.app.state.email,
                http.app.state.writer,
                mailai_options,
            ),
        ),
        # Before the compute: Compute Engine's load balancer calls share its prefix, and the compute
        # part answers the other calls of it. Before the secrets: Secret Manager's broad address
        # takes the Google network addresses too.
        Service(
            "network",
            cloud_network.claims,
            lambda http, rid: cloud_network.serve(
                http, rid, sessions, settings, http.app.state.network
            ),
        ),
        # Before the compute: Azure's custom metric push is a POST to a machine's path ending in
        # /metrics, which the compute part would claim and refuse for its api-version.
        Service(
            "monitor",
            monitor_claims,
            lambda http, rid: serve_monitor(http, rid, sessions, settings, signals.watch),
        ),
        # Before the topics: Cloud Run and Cloud Functions paths sit under the Cloud Tasks prefix
        # too.
        Service(
            "compute",
            compute_claims,
            lambda http, rid: serve_compute(http, rid, sessions, settings, signals.watch),
        ),
        Service(
            "topics",
            topic_claims,
            lambda http, rid: serve_topic(http, rid, sessions, settings, signals.watch),
        ),
        Service(
            "data",
            data_claims,
            lambda http, rid: serve_data(http, rid, sessions, settings),
        ),
        # Before the SQL part: its Oracle address takes the whole /20160918 prefix, which IAM's
        # users, groups and policies share. Before the secrets: Identity Platform's project paths
        # also fit the secrets' broad prefix. Its Entra token address is also the secrets' one; it
        # answers that address itself and hands the Key Vault grants to the secrets' rules
        # (tests/cloud/test_services_claims.py).
        Service(
            "identity",
            lambda raw_path, _query, headers: identity_claims(raw_path, headers),
            lambda http, rid: serve_identity(http, rid, sessions, settings, http.app.state.email),
        ),
        # Before the secrets: a Memorystore path also starts like Secret Manager's.
        Service(
            "sql",
            cloud_sql.claims,
            lambda http, rid: cloud_sql.serve(http, rid, sessions, settings),
        ),
        Service(
            "secrets",
            lambda raw_path, _query, headers: secret_claims(raw_path, headers),
            lambda http, rid: serve_secret(http, rid, sessions, settings),
        ),
    )


def create_app(settings: Settings) -> FastAPI:
    if settings.cloud_secret is None:
        raise ValueError("Set CLOUD_SECRET, a long random value that encrypts the access keys.")
    server_secret = settings.cloud_secret.get_secret_value()
    # Long polls hold no connection while they wait, so a small pool is enough.
    engine = create_async_engine(
        settings.database_url,
        pool_size=8,
        max_overflow=4,
        pool_pre_ping=True,
        hide_parameters=True,
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    signals = Signals()
    network_state = cloud_network.Network()
    mailai_options = MailaiOptions(
        google=GoogleAiSettings(), azure=AzureMailaiSettings(), oracle=OracleMailaiSettings()
    )
    listed = services(sessions, settings, signals, mailai_options)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        signals.stopping.clear()
        ready = asyncio.Event()
        listener = asyncio.create_task(listen(settings.database_url, signals, ready))
        await ready.wait()
        bus_server = await bus_listener.start(
            settings, Broker(settings, sessions, signals.watch), Admin(sessions, settings)
        )
        grpc_server = await cloud_grpc.start(
            settings.cloud_grpc_port,
            [
                # First, so its google.longrunning.Operations is the one that answers.
                *operations_grpc.grpc_handlers(sessions, settings),
                *monitor_grpc_handlers(sessions, settings),
                *firestore_grpc.grpc_handlers(sessions, settings),
                *bigtable_grpc.grpc_handlers(sessions, settings),
                *network_grpc.grpc_handlers(sessions, settings),
                *compute_grpc.grpc_handlers(sessions, settings),
                *functions_grpc.grpc_handlers(sessions, settings),
                *build_grpc.grpc_handlers(sessions, settings),
                *registry_grpc.grpc_handlers(sessions, settings),
            ],
            cert=settings.cloud_tls_cert,
            key=settings.cloud_tls_key,
        )
        # The certificate authority gets CLOUD_SECRET before any network call. The DNS server and
        # the proxy start only when a network switch, or an ACME order, needs them.
        network_authority.use_secret(server_secret)
        await network_state.start()
        stop_proxy = await cloud_network.start_proxy(settings)
        try:
            await cloud_sql.settle_starting(sessions, settings)
        except Exception as error:  # Starting instances are looked at again when described.
            log.error("sql start failed: %s", type(error).__name__)
        started = await compute_running.start(sessions, settings)
        async with httpx.AsyncClient() as http:
            pushes = topic_push.Sender(
                sessions, settings, topic_push.mailer_for(settings, http), wake=signals.work.set
            )
            app.state.pushes = pushes
            worker = asyncio.create_task(
                background(sessions, settings, signals, pushes, network_state)
            )
            yield
            signals.stop()
            await worker
            await pushes.close()
        await compute_running.stop(started)
        await cloud_grpc.stop(grpc_server)
        if stop_proxy is not None:
            await stop_proxy()
        await network_state.stop()
        if bus_server is not None:
            bus_server.close()
            await bus_server.wait_closed()
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)
        await engine.dispose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.sessions = sessions
    app.state.signals = signals
    # The network part's routing and DNS state. The server's lifespan starts and stops it.
    app.state.network = network_state
    # The app's mail sender and AI provider, set by commands.serve. None: mail and AI calls refuse.
    app.state.email = None
    app.state.writer = None

    async def caller_of(request: Request, body: bytes, service: str) -> Caller:
        async with sessions() as session:
            return await authenticate(
                session,
                method=request.method,
                path=request.scope["raw_path"].decode("latin-1"),
                query=request.scope["query_string"].decode("latin-1"),
                headers=request.headers,
                body=body,
                service=service,
                region=settings.cloud_region,
                server_secret=server_secret,
                now=datetime.now(UTC),
            )

    async def run(
        operation: Operation, caller: Caller, base_url: str, values: Params
    ) -> dict[str, Any]:
        async with sessions.begin() as session:
            context = Context(session, settings, caller, base_url, datetime.now(UTC))
            return await operation(context, values)

    async def sqs_action(
        request: Request, caller: Caller, action: str, values: Params
    ) -> dict[str, Any]:
        base_url = f"{request.url.scheme}://{request.headers['host']}"
        if action == "ReceiveMessage":
            return await receive(
                sessions,
                settings,
                signals,
                caller,
                base_url,
                values,
                request.is_disconnected,
            )
        if action not in SQS:
            raise CloudError("InvalidAction", f"The action {action} is not an SQS action.")
        return await run(SQS[action], caller, base_url, values)

    async def scheduler(request: Request, request_id: str) -> Response:
        body = await _body(request)
        caller = await caller_of(request, body, "scheduler")
        raw = request.scope["raw_path"].decode("latin-1").strip("/")
        collection, _, rest = raw.partition("/")
        operation = SCHEDULER.get((request.method, collection, bool(rest)))
        if operation is None:
            raise CloudError("ResourceNotFoundException", "There is no such operation.")
        values: dict[str, Any] = {}
        for key, value in request.query_params.multi_items():
            if key in ("TagKeys",):
                values.setdefault(key, []).append(value)
            else:
                # The API reference spells these two in lower case in the address.
                values[{"groupName": "GroupName", "clientToken": "ClientToken"}.get(key, key)] = (
                    value
                )
        values |= _json_body(body, validation)
        if rest:
            values["ResourceArn" if collection == "tags" else "Name"] = unquote(rest)
        result = await run(operation, caller, "", values)
        return Response(json.dumps(result), media_type="application/json")

    async def sqs_json(request: Request, request_id: str) -> Response:
        body = await _body(request)
        caller = await caller_of(request, body, "sqs")
        service, _, action = request.headers["x-amz-target"].partition(".")
        if service != "AmazonSQS":
            raise CloudError("InvalidAction", "The x-amz-target is not an SQS action.")
        values = _json_body(body, lambda message: CloudError("InvalidParameterValue", message))
        result = await sqs_action(request, caller, action, values)
        return Response(json.dumps(result), media_type=JSON_TYPE)

    async def sqs_query(request: Request, request_id: str) -> Response:
        body = await _body(request)
        caller = await caller_of(request, body, "sqs")
        sent = body if request.method == "POST" else request.scope["query_string"]
        form = dict(parse_qsl(sent.decode("utf-8", "replace"), keep_blank_values=True))
        action, values = query.request(form)
        # Old clients post to the queue's own address without a QueueUrl.
        if request.url.path != "/":
            values.setdefault("QueueUrl", str(request.url.replace(query="")))
        result = await sqs_action(request, caller, action, values)
        return Response(query.answer(action, result, request_id), media_type=XML_TYPE)

    @app.api_route(
        "/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "MERGE", "OPTIONS"]
    )
    async def handle(request: Request) -> Response:
        request_id = str(uuid4())
        raw_path = request.scope["raw_path"].decode("latin-1")
        query = request.scope["query_string"].decode("latin-1")
        # The clouds' own calls answer in their own shapes, so they are asked before the queues.
        for service in listed:
            if service.claims(raw_path, query, request.headers):
                answer = await service.serve(request, request_id)
                if answer is not None:
                    return answer
        # A call that names a Google API is Google's to refuse when no part of ours claims it.
        if google_hosts.named(request.headers) is not None:
            return _google_not_found()
        first = request.url.path.strip("/").partition("/")[0]
        if "x-amz-target" in request.headers:
            protocol, work = "json", sqs_json
        elif first in ("schedules", "schedule-groups", "tags"):
            protocol, work = "rest", scheduler
        else:
            protocol, work = "query", sqs_query
        try:
            # No queue, scheduler or JSON call takes OPTIONS: its query would run the action.
            if request.method == "OPTIONS":
                raise CloudError("MethodNotAllowed", "This address does not take OPTIONS.")
            response = await work(request, request_id)
        except CloudError as error:
            response = _refusal(protocol, error, request_id)
        except DataError:
            # Postgres takes no NUL character in a name or a schedule.
            message = "A value holds a character that cannot be stored."
            refused = validation(message) if protocol == "rest" else invalid(message)
            response = _refusal(protocol, refused, request_id)
        except Exception as error:
            # Only the type: a database error can quote a message body.
            log.error("request failed: %s", type(error).__name__)
            failure = CloudError("InternalFailure", "The server failed. Try again.")
            if protocol == "rest":
                failure = CloudError("InternalServerException", failure.message)
            response = _refusal(protocol, failure, request_id, status=500)
        response.headers["x-amzn-requestid"] = request_id
        return response

    return app


def _google_not_found() -> Response:
    body = {
        "error": {
            "code": 404,
            "message": "This address is not one of this server's calls.",
            "status": "NOT_FOUND",
        }
    }
    return Response(json.dumps(body), 404, media_type="application/json")


def _refusal(
    protocol: str, error: CloudError, request_id: str, status: int | None = None
) -> Response:
    status = status or error.status
    if protocol == "query":
        return Response(query.error(error, request_id), status, media_type=XML_TYPE)
    if protocol == "rest":
        return Response(
            json.dumps({"Message": error.message}),
            status,
            headers={"x-amzn-errortype": error.code},
            media_type="application/json",
        )
    fault = "Receiver" if status >= 500 else "Sender"
    body = {"__type": f"com.amazonaws.sqs#{error.code}", "message": error.message}
    return Response(
        json.dumps(body),
        status,
        headers={"x-amzn-query-error": f"{error.query_code};{fault}"},
        media_type=JSON_TYPE,
    )
