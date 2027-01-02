"""The HTTP server: checks each request's signature and runs the operation.

Long polls wait for a Postgres notification, so an idle poll costs no database query.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from urllib.parse import parse_qsl, unquote
from uuid import uuid4

import psycopg
from fastapi import FastAPI, Request, Response
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud import delivery, messages, moves, query, queues, schedules, secret_store
from app.cloud.auth import Caller, authenticate
from app.cloud.context import WORK_CHANNEL, Context
from app.cloud.errors import CloudError, invalid, validation
from app.cloud.params import Params
from app.cloud.secrets import claims as secret_claims
from app.cloud.secrets import purge_versions as purge_secret_versions
from app.cloud.secrets import serve as serve_secret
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


class Signals:
    """Wakes the long polls of a queue, and the delivery loop."""

    def __init__(self) -> None:
        self.waiting: dict[int, set[asyncio.Event]] = {}
        self.work = asyncio.Event()
        self.stopping = asyncio.Event()

    @contextmanager
    def watch(self, queue_id: int) -> Iterator[asyncio.Event]:
        event = asyncio.Event()
        self.waiting.setdefault(queue_id, set()).add(event)
        try:
            yield event
        finally:
            self.waiting[queue_id].discard(event)
            if not self.waiting[queue_id]:
                del self.waiting[queue_id]

    def wake(self, queue_id: int) -> None:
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
                ready.set()
                # What happened while nothing listened is unknown, so everyone looks again.
                signals.wake_all()
                async for notice in heard.notifies():
                    if notice.channel == WORK_CHANNEL:
                        signals.work.set()
                    else:
                        signals.wake(int(notice.payload))
        except (psycopg.Error, OSError) as error:
            log.error("listening failed: %s", type(error).__name__)
            await asyncio.sleep(1)


async def background(sessions: Sessions, settings: Settings, signals: Signals) -> None:
    """Fires schedules, runs move tasks and removes expired messages."""
    expire_at = datetime.min.replace(tzinfo=UTC)
    while not signals.stopping.is_set():
        signals.work.clear()
        wait = IDLE
        try:
            now = datetime.now(UTC)
            due = [await delivery.tick(sessions, settings, now)]
            async with sessions.begin() as session:
                due.append(await moves.run(session, settings, now))
            if now >= expire_at:
                async with sessions.begin() as session:
                    await messages.expire(session, now)
                    await secret_store.purge(session, now)
                    await purge_secret_versions(session, now)
                expire_at = now + EXPIRE_EVERY
            left = [(when - datetime.now(UTC)).total_seconds() for when in due if when]
            wait = max(0.0, min([IDLE, *left]))
        except Exception as error:  # The database is away, or a bad row. Try again.
            log.error("background work failed: %s", type(error).__name__)
            wait = 1.0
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

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        signals.stopping.clear()
        ready = asyncio.Event()
        listener = asyncio.create_task(listen(settings.database_url, signals, ready))
        await ready.wait()
        worker = asyncio.create_task(background(sessions, settings, signals))
        yield
        signals.stop()
        await worker
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)
        await engine.dispose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.sessions = sessions
    app.state.signals = signals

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

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def handle(request: Request) -> Response:
        request_id = str(uuid4())
        # The four clouds' secrets calls answer in their own shapes, so they go first.
        if secret_claims(request.scope["raw_path"].decode("latin-1"), request.headers):
            return await serve_secret(request, request_id, sessions, settings)
        first = request.url.path.strip("/").partition("/")[0]
        if "x-amz-target" in request.headers:
            protocol, work = "json", sqs_json
        elif first in ("schedules", "schedule-groups", "tags"):
            protocol, work = "rest", scheduler
        else:
            protocol, work = "query", sqs_query
        try:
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
