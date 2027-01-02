"""Pushes: one sender for all four clouds, run by the server's background loop.

A push is sent to an https address whose every resolved address is public. The connection goes
to the address that was checked, with the name kept for the certificate, so a second lookup
cannot send the data elsewhere. Redirects are not followed, and the answer is read to 64 KB at
most. Each cloud says its own retry rule (`Retry`) and which answers count as done, retried or
dead (`Answers`).

The sender starts its pushes and does not wait for them, so one slow address does not hold up
the loop or the others. At most CONCURRENCY pushes are in the air, and PER_ADDRESS to one
address. A queue's own limits (`limits`) hold back its pushes, and a paused queue sends none.
Each try ends at the push's deadline, and the mail sender is called only when email pushes are on.

A row is leased while it is sent. A sender that dies leaves the row to be sent again after the
lease, so a push is sent at least once, as the clouds send them.
"""

import asyncio
import functools
import logging
import math
import socket
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.automations.web import MAX_BYTES, TIMEOUT, public
from app.cloud.context import WORK_CHANNEL
from app.config import Settings
from app.models import CloudFeed, CloudPush
from app.platforms import PlatformError, connect
from app.platforms.email import Email
from app.platforms.email import Sender as EmailSender

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
# Pushes in the air at once, and to one address at once.
CONCURRENCY = 20
PER_ADDRESS = 4
# Due pushes read per page, and pages read per round, so a long line of held pushes ends.
PAGE = 50
PAGES = 10
# The deadline of one try, unless the push says another. Cloud Tasks allows up to 30 minutes.
DEADLINE = TIMEOUT
LONGEST = 1800.0
# A lease outlasts the deadline by this much.
LEASE_MARGIN = timedelta(seconds=5)
HTTPS_ONLY = "Use an https address."
NO_LOGIN = "An address with a user or a password is not allowed."
NO_NAME = "Use an address with a name in it."
BAD_PORT = "The port of the address is not right."
NOT_FOUND = "That address could not be found."
NOT_PUBLIC = "That address is not a public one, so nothing was sent."
NO_MAIL = "Email pushes are off. Set CLOUD_TOPIC_EMAIL=true to send them."
NOT_SET_UP = "Email is not set up here."
NO_SIGNER = "This push needs a token, and this server cannot sign one for it."
# Run in the transaction that makes a push dead, by cloud: a cloud can move the message to a
# dead letter queue there. Each one is set by its part when its module is imported.
DEAD_HOOKS: dict[str, Callable[[AsyncSession, CloudPush, datetime], Awaitable[None]]] = {}
# Sends one email: the request holds the address and subject, and the body is the text.
Mailer = Callable[[dict[str, Any], bytes], Awaitable[None]]
# Makes the headers of a signed push when it is sent: a token is not kept in the queue. A part
# that sends signed pushes sets its signer for its cloud here.
Signer = Callable[
    [AsyncSession, Settings, dict[str, Any], str, datetime], Awaitable[dict[str, str]]
]
SIGNERS: dict[str, Signer] = {}


class PushRefused(Exception):
    """The address or the email cannot be used. Nothing is sent, and the push is dead."""


@dataclass(frozen=True)
class Retry:
    """A cloud's wait between tries. `done` counts the tries made, the first included.

    The first `immediate` failures are tried again at once. After that, the wait starts at
    `first`, doubles `doublings` + 1 times, then grows by one more step each time, up to
    `largest`. This is Cloud Tasks' rule (with `doublings` 0 the wait grows by `first` each time),
    and Oracle's is `immediate` 1, `first` 60, `doublings` 5, `largest` 1920. The push is dead
    once `attempts` tries are made and `within` seconds have passed since the first try. A limit
    that is None does not count."""

    first: float
    largest: float
    doublings: int = 0
    attempts: int | None = None
    within: float | None = None
    immediate: int = 0

    def delay(self, done: int) -> float:
        """The wait after the try number `done` failed; 0 means try again at once."""
        k = done - 1 - self.immediate
        if k < 0:
            return 0.0
        if k <= self.doublings:
            wait = self.first * 2**k
        else:
            wait = self.first * 2**self.doublings * (k - self.doublings + 1)
        return min(wait, self.largest)

    def give_up(self, done: int, elapsed: float) -> bool:
        if self.attempts is None and self.within is None:
            return False
        enough = self.attempts is None or done >= self.attempts
        late = self.within is None or elapsed >= self.within
        return enough and late


@dataclass(frozen=True)
class Answers:
    """The statuses that finish a push, and those that are tried again. Any other status is
    dead, unless `retry_other` says every other status is tried again, as Pub/Sub and Cloud Tasks
    do. A status is a (low, high) pair, both included."""

    ok: tuple[tuple[int, int], ...]
    retry: tuple[tuple[int, int], ...] = ()
    retry_other: bool = False

    def verdict(self, status: int) -> str:
        if any(low <= status <= high for low, high in self.ok):
            return "done"
        if self.retry_other or any(low <= status <= high for low, high in self.retry):
            return "retry"
        return "dead"


@dataclass(frozen=True)
class Limits:
    """A queue's sending limits: a rate with its burst, the pushes in the air at once, and a
    pause. None means no limit of that kind."""

    per_second: float | None = None
    burst: int = 1
    concurrent: int | None = None
    paused: bool = False


def _number(value: object) -> float | None:
    """A positive, finite number, or None. Python's json reads 1e400 as inf, and a huge int does
    not fit a float, so both are no limit."""
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def limits(feed_settings: Mapping[str, Any]) -> Limits:
    """A queue's limits, from its settings: `max_per_second`, `max_burst`, `max_concurrent` and
    `paused`. A value that is not a positive number is no limit."""
    per_second = _number(feed_settings.get("max_per_second"))
    burst = _number(feed_settings.get("max_burst"))
    concurrent = _number(feed_settings.get("max_concurrent"))
    if burst is None:
        burst = max(1, math.ceil(per_second or 1))
    return Limits(
        per_second=per_second,
        burst=max(1, int(burst)),
        concurrent=None if concurrent is None else max(1, int(concurrent)),
        paused=feed_settings.get("paused") is True,
    )


async def set_paused(session: AsyncSession, feed: CloudFeed, paused: bool) -> None:
    """Pauses or resumes the pushes of a queue, as Cloud Tasks does. A resume wakes the loop."""
    feed.state = "paused" if paused else "active"
    feed.settings = {**feed.settings, "paused": paused}
    await session.execute(select(func.pg_notify(WORK_CHANNEL, "push")))


@dataclass(frozen=True)
class Snap:
    """What a sender needs, copied out of the row before its transaction ends."""

    id: int
    cloud: str
    request: dict[str, Any]
    body: bytes
    retry: Retry
    answers: Answers
    first_at: datetime
    deadline: float
    address: str
    feed_id: int | None


def split_url(url: str, local: bool) -> tuple[str, str, int, str]:
    """Scheme, host, port and path with query. Raises PushRefused with the sentence to show."""
    parts = urlsplit(url)
    if parts.scheme != "https" and not (local and parts.scheme == "http"):
        raise PushRefused(HTTPS_ONLY)
    if parts.username is not None or parts.password is not None:
        raise PushRefused(NO_LOGIN)
    if not parts.hostname:
        raise PushRefused(NO_NAME)
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise PushRefused(BAD_PORT) from None
    path = parts.path or "/"
    return parts.scheme, parts.hostname, port, (f"{path}?{parts.query}" if parts.query else path)


def address_of(request: Mapping[str, Any]) -> str:
    """Who a push is for: the netloc of its address, or its email address. Pushes to one are held
    to PER_ADDRESS at once."""
    if "email" in request:
        return f"mail:{request['email']}"
    return f"web:{urlsplit(str(request.get('url', ''))).netloc}"


async def _address(host: str, port: int, local: bool) -> str:
    """The address to connect to. Every address the name gives must be public, unless local."""
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise PushRefused(NOT_FOUND) from None
    addresses = [str(info[4][0]) for info in found]
    if not local and not all(public(each) for each in addresses):
        raise PushRefused(NOT_PUBLIC)
    return addresses[0]


async def _signed(snap: Snap, settings: Settings, sessions: Sessions, url: str) -> dict[str, str]:
    """The token is made now, when the push goes, so its time is right for every try."""
    signer = SIGNERS.get(snap.cloud)
    if signer is None:
        raise PushRefused(NO_SIGNER)
    async with sessions.begin() as session:
        return await signer(session, settings, snap.request, url, datetime.now(UTC))


async def _post(snap: Snap, settings: Settings, sessions: Sessions) -> int:
    """Sends the push and returns the status of the answer. Raises httpx or OSError on no answer."""
    url = str(snap.request["url"])
    scheme, host, port, path = split_url(url, settings.cloud_push_local)
    ip = await _address(host, port, settings.cloud_push_local)
    netloc = f"[{ip}]" if ":" in ip else ip
    default = (scheme, port) in (("https", 443), ("http", 80))
    headers = {**snap.request.get("headers", {}), "Host": host if default else f"{host}:{port}"}
    # A request may keep "oidc" as None for a push that is not signed, so the value is checked.
    if snap.request.get("oidc"):
        headers.update(await _signed(snap, settings, sessions, url))
    # A proxy from the environment would take the connection away from the checked address.
    async with httpx.AsyncClient(
        timeout=TIMEOUT, follow_redirects=False, trust_env=False
    ) as client:
        async with client.stream(
            snap.request.get("method", "POST"),
            f"{scheme}://{netloc}:{port}{path}",
            headers=headers,
            content=snap.body,
            extensions={"sni_hostname": host},
        ) as reply:
            read = 0
            async for chunk in reply.aiter_bytes():
                read += len(chunk)
                if read > MAX_BYTES:
                    break
            return reply.status_code


async def _send(snap: Snap, settings: Settings, mailer: Mailer | None, sessions: Sessions) -> int:
    if "email" in snap.request:
        if not settings.cloud_topic_email:
            raise PushRefused(NO_MAIL)
        if mailer is None:
            raise PushRefused(NOT_SET_UP)
        await mailer(snap.request, snap.body)
        return 200
    return await _post(snap, settings, sessions)


async def _attempt(
    snap: Snap, settings: Settings, mailer: Mailer | None, sessions: Sessions
) -> tuple[int | None, bool]:
    """(status, refused). A status of None is no answer at all, which is tried again. The whole
    try, name lookup and mail included, ends at the push's deadline."""
    try:
        async with asyncio.timeout(snap.deadline):
            return await _send(snap, settings, mailer, sessions), False
    except PushRefused:
        return None, True
    except (TimeoutError, OSError, httpx.HTTPError, PlatformError) as error:
        # Only the type: an error can quote the address.
        log.info("push got no answer: %s", type(error).__name__)
        return None, False
    except Exception as error:
        # A part's signer or the mail sender failed. The push is tried again, as a no answer.
        log.error("push try failed: %s", type(error).__name__)
        return None, False


def _deadline(value: float) -> float:
    return min(max(float(value), 1.0), LONGEST)


async def enqueue(
    session: AsyncSession,
    *,
    cloud: str,
    request: dict[str, Any],
    body: bytes,
    retry: Retry,
    answers: Answers,
    settings: Settings,
    now: datetime,
    at: datetime | None = None,
    subscription_id: int | None = None,
    feed_id: int | None = None,
    deadline: float = DEADLINE,
) -> CloudPush:
    """Waits one push to be sent at `at` (now when None). Refuses an address the sender would not
    call, and an email when email pushes are off, so nothing is queued that cannot be sent. Each
    try ends at `deadline` seconds."""
    if "email" in request:
        if not settings.cloud_topic_email:
            raise PushRefused(NO_MAIL)
    else:
        split_url(request["url"], settings.cloud_push_local)
    row = CloudPush(
        cloud=cloud,
        subscription_id=subscription_id,
        feed_id=feed_id,
        request=request,
        body=body,
        settings={
            "retry": asdict(retry),
            "answers": asdict(answers),
            "deadline": _deadline(deadline),
        },
        next_at=at or now,
        first_at=now,
    )
    session.add(row)
    await session.flush()
    # Wakes the loop, so a push due now is not left to the next look.
    await session.execute(select(func.pg_notify(WORK_CHANNEL, "push")))
    return row


def _snap(row: CloudPush) -> Snap:
    rules = row.settings
    answers = rules["answers"]
    return Snap(
        id=row.id,
        cloud=row.cloud,
        request=row.request,
        body=row.body,
        retry=Retry(**rules["retry"]),
        answers=Answers(
            ok=tuple(map(tuple, answers["ok"])),
            retry=tuple(map(tuple, answers["retry"])),
            retry_other=answers["retry_other"],
        ),
        first_at=row.first_at,
        deadline=float(rules.get("deadline", DEADLINE)),
        address=address_of(row.request),
        feed_id=row.feed_id,
    )


async def _record(
    sessions: Sessions, snap: Snap, status: int | None, refused: bool, now: datetime
) -> None:
    """Applies the cloud's verdict on one try: done, waiting for the next, or dead."""
    async with sessions.begin() as session:
        row = await session.get(CloudPush, snap.id, with_for_update=True)
        if row is None:
            return
        row.attempts += 1
        row.last_status = status
        if refused:
            verdict = "dead"
        elif status is None:
            verdict = "retry"
        else:
            verdict = snap.answers.verdict(status)
        if verdict == "done":
            await session.delete(row)
        elif verdict == "dead" or snap.retry.give_up(
            row.attempts, (now - snap.first_at).total_seconds()
        ):
            row.state = "dead"
            hook = DEAD_HOOKS.get(row.cloud)
            if hook is not None:
                # A savepoint: a failed dead letter step must not undo the dead state, or the
                # push would be sent again every lease, for ever.
                try:
                    async with session.begin_nested():
                        await hook(session, row, now)
                except Exception as error:
                    log.error("dead letter step failed: %s", type(error).__name__)
        else:
            row.next_at = now + timedelta(seconds=snap.retry.delay(row.attempts))


def _not_paused() -> Any:
    return or_(CloudPush.feed_id.is_(None), CloudFeed.state != "paused")


async def _next_due(sessions: Sessions, now: datetime) -> datetime | None:
    """When the next waiting push comes due after `now`: a retry, a lease end, or a push's time.
    A due push that waits for a slot is not counted, since a push that ends wakes the loop."""
    async with sessions() as session:
        found = await session.execute(
            select(func.min(CloudPush.next_at))
            .outerjoin(CloudFeed, CloudFeed.id == CloudPush.feed_id)
            .where(CloudPush.state == "waiting", CloudPush.next_at > now, _not_paused())
        )
        return found.scalar_one_or_none()


@dataclass
class Blocked:
    """The addresses and queues whose slots are full in one round. Their due pushes are left out
    of the next pages, so the pushes behind them are reached, as a slow address must not hold up
    the others."""

    addresses: set[str] = field(default_factory=set)
    feeds: set[int] = field(default_factory=set)


def _unblocked(blocked: Blocked) -> list[Any]:
    """The clauses that leave out the pushes of a full address or queue. An address is the host
    of a web push or the email of a mail push, as `address_of` gives it. SQL cuts the host at the
    first slash, which is the same host unless a query or fragment follows it directly, and the
    sender checks every push again, so nothing goes to a full address."""
    clauses: list[Any] = []
    mail = [each[len("mail:") :] for each in blocked.addresses if each.startswith("mail:")]
    web = [each[len("web:") :] for each in blocked.addresses if each.startswith("web:")]
    if mail:
        email = CloudPush.request["email"].astext
        clauses.append(or_(email.is_(None), email.not_in(mail)))
    if web:
        url = CloudPush.request["url"].astext
        host = func.split_part(func.split_part(url, "://", 2), "/", 1)
        clauses.append(or_(url.is_(None), host.not_in(web)))
    if blocked.feeds:
        feed_ids = sorted(blocked.feeds)
        clauses.append(or_(CloudPush.feed_id.is_(None), CloudPush.feed_id.not_in(feed_ids)))
    return clauses


async def _due_page(
    session: AsyncSession, now: datetime, after: tuple[datetime, int] | None, blocked: Blocked
) -> list[tuple[CloudPush, dict[str, Any] | None]]:
    """The next page of due pushes with their queue's settings, locked, after `after`, and not
    of a full address or queue."""
    query = (
        select(CloudPush, CloudFeed.settings)
        .outerjoin(CloudFeed, CloudFeed.id == CloudPush.feed_id)
        .where(
            CloudPush.state == "waiting",
            CloudPush.next_at <= now,
            _not_paused(),
            *_unblocked(blocked),
        )
        .order_by(CloudPush.next_at, CloudPush.id)
        .limit(PAGE)
        .with_for_update(of=CloudPush, skip_locked=True)
    )
    if after is not None:
        query = query.where(tuple_(CloudPush.next_at, CloudPush.id) > after)
    found = await session.execute(query)
    return [(row, feed_settings) for row, feed_settings in found.all()]


def _release(counter: Counter[Any], key: Any) -> None:
    counter[key] -= 1
    if counter[key] <= 0:
        del counter[key]


class Sender:
    """The sender of the pushes of all clouds. `tick` starts the pushes that may go now and
    returns at once, and `close` stops the ones in the air. Their rows stay leased, so they are
    sent again after the lease, as a sender that died would leave them."""

    def __init__(
        self,
        sessions: Sessions,
        settings: Settings,
        mailer: Mailer | None = None,
        wake: Callable[[], None] | None = None,
    ) -> None:
        self.sessions = sessions
        self.settings = settings
        self.mailer = mailer
        # Called when a push ends, so the loop looks again for the ones that were held back.
        self.wake = wake
        self.running: set[asyncio.Task[None]] = set()
        self.per_address: Counter[str] = Counter()
        self.per_feed: Counter[int] = Counter()
        self.tokens: dict[int, tuple[float, datetime]] = {}

    async def tick(self, now: datetime, wait: bool = False) -> datetime | None:
        """Starts the due pushes that may go now, and returns when the next one is due. With
        `wait`, it waits for the pushes it started, and starts more until none is left."""
        await self._start(now)
        while wait and self.running:
            await asyncio.wait(list(self.running))
            await self._start(now)
        return await _next_due(self.sessions, now)

    async def close(self) -> None:
        tasks = list(self.running)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _start(self, now: datetime) -> None:
        room = CONCURRENCY - len(self.running)
        if room <= 0:
            return
        for snap in await self._claim(now, room):
            self.per_address[snap.address] += 1
            if snap.feed_id is not None:
                self.per_feed[snap.feed_id] += 1
            task = asyncio.create_task(self._one(snap, now))
            self.running.add(task)
            task.add_done_callback(functools.partial(self._done, snap=snap))

    async def _claim(self, now: datetime, room: int) -> list[Snap]:
        """Leases up to `room` due pushes that may go now. A push waits while its address or its
        queue's concurrency is full, and waits for a token when the queue has a rate."""
        snaps: list[Snap] = []
        addresses = Counter(self.per_address)
        feeds = Counter(self.per_feed)
        blocked = Blocked()
        async with self.sessions.begin() as session:
            after: tuple[datetime, int] | None = None
            for _ in range(PAGES):
                rows = await _due_page(session, now, after, blocked)
                if not rows:
                    break
                for row, feed_settings in rows:
                    if len(snaps) >= room:
                        break
                    after = (row.next_at, row.id)
                    snap = _snap(row)
                    lim = limits(feed_settings or {})
                    reason = self._slot(snap, lim, addresses, feeds)
                    if reason is not None:
                        if reason == "address":
                            blocked.addresses.add(snap.address)
                        else:
                            # _slot gives "feed" only for a push of a queue, so its id is set.
                            assert snap.feed_id is not None
                            blocked.feeds.add(snap.feed_id)
                        continue
                    wait = self._take_token(snap.feed_id, lim, now)
                    if wait > 0:
                        # Capped, so a very slow rate cannot overflow the time and stop the loop.
                        row.next_at = now + timedelta(seconds=min(wait, LONGEST))
                        continue
                    row.next_at = now + timedelta(seconds=snap.deadline) + LEASE_MARGIN
                    addresses[snap.address] += 1
                    if snap.feed_id is not None:
                        feeds[snap.feed_id] += 1
                    snaps.append(snap)
                if len(snaps) >= room:
                    break
        return snaps

    def _slot(
        self, snap: Snap, lim: Limits, addresses: Counter[str], feeds: Counter[int]
    ) -> str | None:
        """Why the push may not start now: its address or its queue is full. None when it may."""
        if addresses[snap.address] >= PER_ADDRESS:
            return "address"
        if snap.feed_id is None or lim.concurrent is None:
            return None
        return "feed" if feeds[snap.feed_id] >= lim.concurrent else None

    def _take_token(self, feed_id: int | None, lim: Limits, now: datetime) -> float:
        """Takes a token for a push of this queue. Returns 0 when it may go, or else the seconds
        until the next token."""
        if feed_id is None or lim.per_second is None:
            return 0.0
        tokens, at = self.tokens.get(feed_id, (float(lim.burst), now))
        elapsed = max(0.0, (now - at).total_seconds())
        tokens = min(float(lim.burst), tokens + elapsed * lim.per_second)
        if tokens >= 1:
            self.tokens[feed_id] = (tokens - 1, now)
            return 0.0
        self.tokens[feed_id] = (tokens, now)
        return (1 - tokens) / lim.per_second

    async def _one(self, snap: Snap, now: datetime) -> None:
        try:
            status, refused = await _attempt(snap, self.settings, self.mailer, self.sessions)
            await _record(self.sessions, snap, status, refused, now)
        except Exception as error:
            # The row stays leased, so it is sent again after the lease.
            log.error("push not recorded: %s", type(error).__name__)

    def _done(self, task: asyncio.Task[None], *, snap: Snap) -> None:
        self.running.discard(task)
        _release(self.per_address, snap.address)
        if snap.feed_id is not None:
            _release(self.per_feed, snap.feed_id)
        if self.wake is not None:
            self.wake()


def mailer_for(settings: Settings, http: httpx.AsyncClient) -> Mailer | None:
    """The app's own mail sender as the mailer of email pushes, or None when they are off."""
    if not settings.cloud_topic_email:
        return None
    name = settings.email_provider or (
        None if settings.web_origin.startswith("https://") else "outbox"
    )
    if name is None:
        return None
    sender = connect("email", name, http, EmailSender)

    async def send(request: dict[str, Any], body: bytes) -> None:
        await sender.send(
            Email(
                sender=settings.email_from,
                to=str(request["email"]),
                subject=str(request.get("subject") or ""),
                text=body.decode("utf-8", "replace"),
            )
        )

    return send


async def tick(
    sessions: Sessions, settings: Settings, now: datetime, mailer: Mailer | None = None
) -> datetime | None:
    """One round of the sender, which waits for the pushes it starts. The server keeps one
    Sender for its loop instead."""
    return await Sender(sessions, settings, mailer).tick(now, wait=True)
