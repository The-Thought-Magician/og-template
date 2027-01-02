"""The base of the topics service: routing, the Azure sign-ins, feeds, the long poll, the push
sender and the signing keys. No cloud is called, every key is made here, and the server's
background loop is not started, so each step is called by the test."""

import asyncio
import base64
import hashlib
import hmac
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest

from app import config
from app.cloud import topics
from app.cloud.auth import box, server_secret
from app.cloud.call import MAX_BODY, Call, Refused, Request, body_of, headers_of
from app.cloud.server import create_app
from app.cloud.topics import feeds, push, signing, storage_auth, waiting
from app.models import CloudFeed, CloudKey, CloudPush
from tests.reset import empty_tables

Sessions = async_sessionmaker[AsyncSession]
NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
DATE = "Fri, 01 Jan 2027 12:00:00 GMT"
LEASE = timedelta(seconds=30)
RETAIN = timedelta(days=1)
SNS = {
    "authorization": "AWS4-HMAC-SHA256 Credential=AKIDTEST/20270101/us-east-1/sns/aws4_request,"
    " SignedHeaders=host, Signature=abc"
}
SQS = {
    "authorization": "AWS4-HMAC-SHA256 Credential=AKIDTEST/20270101/us-east-1/sqs/aws4_request,"
    " SignedHeaders=host, Signature=abc"
}


@pytest.fixture
async def sessions(tables: None, cloud_settings: config.Settings) -> AsyncIterator[Sessions]:
    """The sessions of a server that is not started: its loop does not run in these tests."""
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        await empty_tables(session)
    yield app.state.sessions


@pytest.fixture
def fake_https(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Answers every push with `handler(request)`, set by the test, and makes no network call."""
    holder: dict[str, Any] = {"handler": lambda request: httpx.Response(200)}
    real = httpx.AsyncClient

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        return real(transport=httpx.MockTransport(holder["handler"]), **kwargs)

    monkeypatch.setattr(push.httpx, "AsyncClient", factory)
    return holder


@contextmanager
def watching(_key: object) -> Iterator[asyncio.Event]:
    yield asyncio.Event()


# Routing ---------------------------------------------------------------------------------------


def test_each_cloud_claims_only_its_own_calls() -> None:
    assert topics.claims("/", "", SNS)
    assert not topics.claims("/", "", SQS)
    assert topics.claims("/v1/projects/p1/topics/orders:publish", "", {})
    assert not topics.claims("/v1/projects/p1/secrets", "", {})
    assert topics.claims("/v2/projects/p1/locations/us-central1/queues/q", "", {})
    assert topics.claims("/acct/queue/messages", "", {"authorization": "SharedKey acct:abc"})
    assert topics.claims("/acct/queue/messages", "se=x&sig=abc", {})
    assert not topics.claims("/secrets/x", "", {"authorization": "Bearer t"})
    assert topics.claims("/20210201/messages", "", {})
    assert not topics.claims("/20180608/secrets", "", {})


# Azure sign-in ---------------------------------------------------------------------------------


def shared_key(key: str, method: str, raw_path: str, query: str, headers: dict[str, str]) -> str:
    text_ = storage_auth.string_to_sign(method, raw_path, query, headers, "devacct")
    mac = hmac.new(base64.b64decode(key), text_.encode(), hashlib.sha256).digest()
    return f"SharedKey devacct:{base64.b64encode(mac).decode()}"


def sas_signature(key: str, fields: dict[str, str]) -> str:
    queue = "/queue/devacct/app-jobs"
    text_ = "\n".join([fields["sp"], fields["st"], fields["se"], queue, "", "", "", fields["sv"]])
    mac = hmac.new(base64.b64decode(key), text_.encode(), hashlib.sha256).digest()
    return base64.b64encode(mac).decode()


async def check(
    sessions: Sessions,
    settings: config.Settings,
    method: str,
    raw_path: str,
    query: str,
    headers: dict[str, str],
) -> Any:
    request = Request(
        method=method,
        raw_path=raw_path,
        query=query,
        headers=headers,
        body=b"",
        request_id="request-1",
    )
    async with sessions.begin() as session:
        return await storage_auth.caller(Call(request, session, settings, NOW))


def test_the_string_to_sign_follows_the_order_azure_uses() -> None:
    headers = {"x-ms-version": "2026-10-06", "x-ms-date": DATE}
    text_ = storage_auth.string_to_sign(
        "GET", "/devacct/app-jobs/messages", "numofmessages=1", headers, "devacct"
    )
    assert text_ == (
        "GET" + "\n" * 12 + f"x-ms-date:{DATE}\nx-ms-version:2026-10-06\n"
        "/devacct/devacct/app-jobs/messages\nnumofmessages:1"
    )


async def test_a_shared_key_call_is_checked_with_the_account_key(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        key = await storage_auth.make_key(session, cloud_settings, "devacct", "app-")
    path, query = "/devacct/app-jobs/messages", "numofmessages=1"
    headers = {"x-ms-date": DATE, "x-ms-version": "2026-10-06"}
    headers["authorization"] = shared_key(key, "GET", path, query, headers)
    caller = await check(sessions, cloud_settings, "GET", path, query, headers)
    assert caller.key_id == "devacct"
    assert caller.queue_prefix == "app-"
    assert caller.cloud == "azure-storage"


async def test_a_wrong_key_or_an_old_date_is_refused(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        key = await storage_auth.make_key(session, cloud_settings, "devacct", None)
    path = "/devacct/app-jobs/messages"
    other = base64.b64encode(b"x" * 64).decode()
    headers = {"x-ms-date": DATE, "x-ms-version": "2026-10-06"}
    headers["authorization"] = shared_key(other, "GET", path, "", headers)
    with pytest.raises(Refused) as wrong:
        await check(sessions, cloud_settings, "GET", path, "", headers)
    assert wrong.value.status == 403
    old = {"x-ms-date": "Fri, 01 Jan 2027 10:00:00 GMT", "x-ms-version": "2026-10-06"}
    old["authorization"] = shared_key(key, "GET", path, "", old)
    with pytest.raises(Refused):
        await check(sessions, cloud_settings, "GET", path, "", old)


async def test_another_clouds_key_is_not_an_azure_account(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        session.add(
            CloudKey(
                id="devacct",
                cloud="amazon",
                secret=box(server_secret(cloud_settings)).encrypt(b"x" * 64),
            )
        )
    headers = {"x-ms-date": DATE}
    headers["authorization"] = shared_key(
        base64.b64encode(b"x" * 64).decode(), "GET", "/devacct/q/messages", "", headers
    )
    with pytest.raises(Refused):
        await check(sessions, cloud_settings, "GET", "/devacct/q/messages", "", headers)


async def test_a_signature_in_the_query_is_checked_and_must_not_be_expired(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        key = await storage_auth.make_key(session, cloud_settings, "devacct", None)
    path = "/devacct/app-jobs/messages"
    fields = {"sp": "raup", "st": "2026-12-31T12:00:00Z", "se": "2027-01-02T12:00:00Z"}
    fields["sv"] = "2026-10-06"
    query = urlencode({**fields, "sig": sas_signature(key, fields)})
    caller = await check(sessions, cloud_settings, "GET", path, query, {})
    assert caller.cloud == "azure-storage"
    expired = {**fields, "se": "2026-12-31T23:00:00Z"}
    query = urlencode({**expired, "sig": sas_signature(key, expired)})
    with pytest.raises(Refused):
        await check(sessions, cloud_settings, "GET", path, query, {})


async def test_a_body_over_the_limit_is_refused() -> None:
    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"x" * (MAX_BODY + 1), "more_body": False}

    http = HttpRequest({"type": "http", "method": "POST", "headers": []}, receive)
    with pytest.raises(Refused) as refused:
        await body_of(http)
    assert refused.value.status == 413


def test_a_header_sent_twice_is_one_header_with_both_values() -> None:
    http = HttpRequest(
        {"type": "http", "headers": [(b"X-A", b"1"), (b"x-a", b"2")]},
    )
    assert headers_of(http) == {"x-a": "1,2"}


# Feeds -----------------------------------------------------------------------------------------


async def new_feed(sessions: Sessions, name: str = "orders") -> int:
    async with sessions.begin() as session:
        row = CloudFeed(cloud="amazon", scope="", name=name)
        session.add(row)
        await session.flush()
        return row.id


async def put(
    sessions: Sessions, feed_id: int, body: bytes = b"m", now: datetime = NOW, **kw: Any
) -> int:
    async with sessions.begin() as session:
        row = await feeds.put(session, feed_id, body, now=now, retention=RETAIN, **kw)
        return row.id


async def take(
    sessions: Sessions, feed_id: int, taking: feeds.Taking, now: datetime = NOW
) -> list[feeds.Taken]:
    async with sessions.begin() as session:
        rows = await feeds.take(session, feed_id, taking, now)
        return [feeds.taken(row) for row in rows]


async def ack(sessions: Sessions, feed_id: int, receipt: Any) -> bool:
    async with sessions.begin() as session:
        return await feeds.ack(session, feed_id, receipt)


async def test_a_taken_message_is_hidden_for_the_lease_and_counts_the_delivery(
    sessions: Sessions,
) -> None:
    feed_id = await new_feed(sessions)
    await put(sessions, feed_id, b"one")
    taking = feeds.Taking(lease=LEASE, limit=10)
    first = await take(sessions, feed_id, taking)
    assert [row.body for row in first] == [b"one"]
    assert await take(sessions, feed_id, taking) == []
    again = await take(sessions, feed_id, taking, NOW + LEASE + timedelta(seconds=1))
    assert [row.attempts for row in again] == [2]
    assert again[0].receipt != first[0].receipt


async def test_only_the_last_receipt_settles_a_message(sessions: Sessions) -> None:
    feed_id = await new_feed(sessions)
    await put(sessions, feed_id)
    taking = feeds.Taking(lease=LEASE, limit=10)
    [first] = await take(sessions, feed_id, taking)
    later = NOW + LEASE + timedelta(seconds=1)
    [second] = await take(sessions, feed_id, taking, later)
    assert await ack(sessions, feed_id, first.receipt) is False
    assert await ack(sessions, feed_id, second.receipt) is True
    assert await take(sessions, feed_id, taking, later + LEASE * 10) == []


async def test_two_takers_at_once_never_hold_the_same_message(sessions: Sessions) -> None:
    feed_id = await new_feed(sessions)
    await put(sessions, feed_id)
    taking = feeds.Taking(lease=LEASE, limit=10)
    async with sessions.begin() as first:
        assert len(await feeds.take(first, feed_id, taking, NOW)) == 1
        async with sessions.begin() as second:
            assert await feeds.take(second, feed_id, taking, NOW) == []


async def test_change_can_free_a_message_and_rotates_its_receipt(sessions: Sessions) -> None:
    feed_id = await new_feed(sessions)
    await put(sessions, feed_id)
    taking = feeds.Taking(lease=LEASE, limit=10)
    [got] = await take(sessions, feed_id, taking)
    async with sessions.begin() as session:
        row = await feeds.change(
            session, feed_id, got.receipt, wait=timedelta(0), now=NOW, rotate=True
        )
        assert row is not None
        rotated = row.receipt
    assert rotated != got.receipt
    assert await ack(sessions, feed_id, got.receipt) is False
    [again] = await take(sessions, feed_id, taking)
    assert again.attempts == 2


async def test_an_ordering_key_lets_one_message_of_a_key_go_at_a_time(sessions: Sessions) -> None:
    feed_id = await new_feed(sessions)
    await put(sessions, feed_id, b"a1", order_key="a")
    await put(sessions, feed_id, b"a2", order_key="a")
    await put(sessions, feed_id, b"b1", order_key="b")
    taking = feeds.Taking(lease=LEASE, limit=10, ordered=True)
    got = await take(sessions, feed_id, taking)
    assert [row.body for row in got] == [b"a1", b"b1"]
    assert await ack(sessions, feed_id, got[0].receipt) is True
    assert [row.body for row in await take(sessions, feed_id, taking)] == [b"a2"]


async def test_a_channel_filter_takes_only_its_own_messages(sessions: Sessions) -> None:
    feed_id = await new_feed(sessions)
    await put(sessions, feed_id, b"x", channel="x")
    await put(sessions, feed_id, b"y", channel="y")
    got = await take(sessions, feed_id, feeds.Taking(lease=LEASE, limit=10, channel="y"))
    assert [row.body for row in got] == [b"y"]


async def test_a_channel_gives_one_batch_at_a_time(sessions: Sessions) -> None:
    feed_id = await new_feed(sessions)
    await put(sessions, feed_id, b"1", channel="c")
    await put(sessions, feed_id, b"2", channel="c")
    taking = feeds.Taking(lease=LEASE, limit=1, one_batch=True)
    assert len(await take(sessions, feed_id, taking)) == 1
    assert await take(sessions, feed_id, taking) == []


async def test_a_delayed_message_waits_for_its_delay(sessions: Sessions) -> None:
    feed_id = await new_feed(sessions)
    await put(sessions, feed_id, delay=timedelta(minutes=10))
    taking = feeds.Taking(lease=LEASE, limit=10)
    assert await take(sessions, feed_id, taking) == []
    later = NOW + timedelta(minutes=11)
    assert len(await take(sessions, feed_id, taking, later)) == 1


async def test_expire_removes_what_is_past_its_retention(sessions: Sessions) -> None:
    feed_id = await new_feed(sessions)
    await put(sessions, feed_id)
    past = NOW + RETAIN + timedelta(seconds=1)
    assert await take(sessions, feed_id, feeds.Taking(lease=LEASE, limit=10), past) == []
    async with sessions.begin() as session:
        await feeds.expire(session, past)
    async with sessions.begin() as session:
        left = await session.execute(text("SELECT count(*) FROM cloud_feed_messages"))
        assert left.scalar_one() == 0


async def test_a_message_used_up_goes_to_the_dead_letter_feed(sessions: Sessions) -> None:
    feed_id = await new_feed(sessions)
    dead_id = await new_feed(sessions, "orders-dead")
    await put(sessions, feed_id, b"bad")
    taking = feeds.Taking(
        lease=timedelta(seconds=1), limit=10, max_attempts=2, dead_feed_id=dead_id
    )
    assert len(await take(sessions, feed_id, taking, NOW)) == 1
    assert len(await take(sessions, feed_id, taking, NOW + timedelta(seconds=2))) == 1
    assert await take(sessions, feed_id, taking, NOW + timedelta(seconds=4)) == []
    dead_taking = feeds.Taking(lease=LEASE, limit=10)
    [dead] = await take(sessions, dead_id, dead_taking, NOW + timedelta(seconds=4))
    assert dead.body == b"bad"
    assert dead.attributes[feeds.DEAD_FROM] == str(feed_id)


def test_a_prefix_key_sees_only_its_own_names() -> None:
    assert not feeds.allowed(None, "anything")
    assert feeds.allowed("", "anything")
    assert feeds.allowed("app-", "app-orders")
    assert not feeds.allowed("app-", "orders")


async def test_a_long_poll_returns_at_once_or_at_the_end_of_its_wait(sessions: Sessions) -> None:
    feed_id = await new_feed(sessions)
    taking = feeds.Taking(lease=LEASE, limit=10)
    assert await waiting.poll(sessions, watching, feed_id, taking, wait=0.05) == []
    await put(sessions, feed_id, b"now", now=datetime.now(UTC))
    got = await waiting.poll(sessions, watching, feed_id, taking, wait=5)
    assert [row.body for row in got] == [b"now"]


# Pushes ----------------------------------------------------------------------------------------


def test_cloud_tasks_backoff_doubles_then_grows_linearly() -> None:
    retry = push.Retry(first=10, largest=3600, doublings=3)
    assert [retry.delay(n) for n in range(1, 8)] == [10, 20, 40, 80, 160, 240, 320]


def test_oracle_backoff_retries_once_at_once_then_doubles_to_32_minutes() -> None:
    retry = push.Retry(first=60, largest=1920, doublings=5, immediate=1, within=7200)
    assert [retry.delay(n) for n in range(1, 9)] == [0, 60, 120, 240, 480, 960, 1920, 1920]


def test_a_push_gives_up_only_when_both_limits_are_used_up() -> None:
    retry = push.Retry(first=1, largest=1, attempts=3, within=100)
    assert not retry.give_up(2, 500)
    assert not retry.give_up(3, 50)
    assert retry.give_up(3, 100)
    assert not push.Retry(first=1, largest=1).give_up(50, 1e9)


def test_each_cloud_answers_done_retry_or_dead() -> None:
    sns = push.Answers(ok=((200, 299),), retry=((500, 599), (429, 429)))
    assert [sns.verdict(s) for s in (204, 503, 429, 404)] == ["done", "retry", "retry", "dead"]
    pubsub = push.Answers(ok=((102, 102), (200, 202), (204, 204)), retry_other=True)
    assert [pubsub.verdict(s) for s in (200, 404)] == ["done", "retry"]


def test_a_push_address_is_plain_https_without_login_or_a_bad_port() -> None:
    assert push.split_url("https://example.com/a?b=1", False) == (
        "https",
        "example.com",
        443,
        "/a?b=1",
    )
    assert push.split_url("https://example.com:8443", False)[2] == 8443
    for url in ("http://example.com/", "https://u:p@example.com/", "https://example.com:99999/"):
        with pytest.raises(push.PushRefused):
            push.split_url(url, False)
    assert push.split_url("http://127.0.0.1:8080/x", True) == ("http", "127.0.0.1", 8080, "/x")


async def test_an_address_that_is_not_public_is_refused() -> None:
    with pytest.raises(push.PushRefused):
        await push._address("10.0.0.1", 443, False)
    assert await push._address("127.0.0.1", 8080, True) == "127.0.0.1"


async def queue_push(
    sessions: Sessions,
    settings: config.Settings,
    url: str = "https://93.184.216.34/hook",
    retry: push.Retry | None = None,
    at: datetime | None = None,
    feed_id: int | None = None,
) -> int:
    answers = push.Answers(ok=((200, 299),), retry=((500, 599),))
    async with sessions.begin() as session:
        row = await push.enqueue(
            session,
            cloud="amazon",
            request={"method": "POST", "url": url, "headers": {}},
            body=b"hello",
            retry=retry or push.Retry(first=1, largest=1, attempts=2),
            answers=answers,
            settings=settings,
            now=NOW,
            at=at,
            feed_id=feed_id,
        )
        return row.id


async def push_row(sessions: Sessions, push_id: int) -> CloudPush | None:
    async with sessions() as session:
        return await session.get(CloudPush, push_id)


async def test_a_push_answered_with_success_is_done(
    sessions: Sessions, cloud_settings: config.Settings, fake_https: dict[str, Any]
) -> None:
    push_id = await queue_push(sessions, cloud_settings)
    await push.tick(sessions, cloud_settings, NOW)
    assert await push_row(sessions, push_id) is None


async def test_a_failing_dead_letter_step_still_leaves_the_push_dead(
    sessions: Sessions,
    cloud_settings: config.Settings,
    fake_https: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(session: AsyncSession, row: CloudPush, now: datetime) -> None:
        raise RuntimeError("no dead letter queue")

    monkeypatch.setitem(push.DEAD_HOOKS, "amazon", broken)
    fake_https["handler"] = lambda request: httpx.Response(404)
    push_id = await queue_push(sessions, cloud_settings)
    await push.tick(sessions, cloud_settings, NOW)
    row = await push_row(sessions, push_id)
    assert row is not None
    assert (row.state, row.attempts) == ("dead", 1)


async def test_a_push_is_tried_again_then_dead_when_its_attempts_run_out(
    sessions: Sessions, cloud_settings: config.Settings, fake_https: dict[str, Any]
) -> None:
    fake_https["handler"] = lambda request: httpx.Response(503)
    push_id = await queue_push(sessions, cloud_settings)
    due = await push.tick(sessions, cloud_settings, NOW)
    row = await push_row(sessions, push_id)
    assert row is not None
    assert (row.state, row.attempts, row.last_status) == ("waiting", 1, 503)
    assert due == NOW + timedelta(seconds=1)
    await push.tick(sessions, cloud_settings, NOW + timedelta(seconds=1))
    row = await push_row(sessions, push_id)
    assert row is not None
    assert (row.state, row.attempts) == ("dead", 2)


async def test_a_redirect_is_not_followed(
    sessions: Sessions, cloud_settings: config.Settings, fake_https: dict[str, Any]
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://93.184.216.34/other"})

    fake_https["handler"] = handler
    push_id = await queue_push(sessions, cloud_settings)
    await push.tick(sessions, cloud_settings, NOW)
    assert len(calls) == 1
    row = await push_row(sessions, push_id)
    assert row is not None
    assert row.state == "dead"


async def test_a_private_address_is_never_called(
    sessions: Sessions, cloud_settings: config.Settings, fake_https: dict[str, Any]
) -> None:
    calls: list[str] = []
    fake_https["handler"] = lambda request: calls.append(str(request.url)) or httpx.Response(200)
    push_id = await queue_push(sessions, cloud_settings, url="https://10.0.0.1/hook")
    await push.tick(sessions, cloud_settings, NOW)
    assert calls == []
    row = await push_row(sessions, push_id)
    assert row is not None
    assert row.state == "dead"


async def test_a_local_address_is_called_only_when_local_pushes_are_on(
    sessions: Sessions, cloud_settings: config.Settings, fake_https: dict[str, Any]
) -> None:
    local = cloud_settings.model_copy(update={"cloud_push_local": True})
    push_id = await queue_push(sessions, local, url="http://127.0.0.1:9/x")
    await push.tick(sessions, local, NOW)
    assert await push_row(sessions, push_id) is None
    with pytest.raises(push.PushRefused):
        await queue_push(sessions, cloud_settings, url="http://127.0.0.1:9/x")


async def test_an_email_push_is_refused_while_email_pushes_are_off(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        with pytest.raises(push.PushRefused):
            await push.enqueue(
                session,
                cloud="amazon",
                request={"email": "a@example.com"},
                body=b"",
                retry=push.Retry(first=1, largest=1),
                answers=push.Answers(ok=((200, 299),)),
                settings=cloud_settings,
                now=NOW,
            )


async def test_a_push_waits_for_its_time(
    sessions: Sessions, cloud_settings: config.Settings, fake_https: dict[str, Any]
) -> None:
    calls: list[str] = []
    fake_https["handler"] = lambda request: calls.append("sent") or httpx.Response(200)
    push_id = await queue_push(sessions, cloud_settings, at=NOW + timedelta(minutes=1))
    await push.tick(sessions, cloud_settings, NOW)
    assert calls == []
    assert await push_row(sessions, push_id) is not None


# Signing keys ----------------------------------------------------------------------------------


async def test_a_signing_key_is_made_once_and_its_certificate_matches_it(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        pem = await signing.certificate_pem(session, cloud_settings, "sns-test", "sns.example")
        again = await signing.certificate_pem(session, cloud_settings, "sns-test", "sns.example")
        private = await signing.private_key(session, cloud_settings, "sns-test")
    assert again == pem
    certificate = x509.load_pem_x509_certificate(pem.encode())
    public = certificate.public_key()
    assert isinstance(public, rsa.RSAPublicKey)
    assert isinstance(private, rsa.RSAPrivateKey)
    assert public.public_numbers() == private.public_key().public_numbers()
    signature = signing.sign_rsa(private, b"data", "sha256")
    public.verify(signature, b"data", padding.PKCS1v15(), hashes.SHA256())


def test_only_sha1_and_sha256_are_signing_algorithms() -> None:
    private = signing.rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(ValueError):
        signing.sign_rsa(private, b"data", "md5")


def test_a_jwk_carries_the_public_modulus_and_exponent() -> None:
    private = signing.rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key = signing.jwk(private.public_key(), "kid-1")
    assert (key["kty"], key["kid"]) == ("RSA", "kid-1")
    modulus = key["n"] + "=" * (-len(key["n"]) % 4)
    assert int.from_bytes(base64.urlsafe_b64decode(modulus), "big") == (
        private.public_key().public_numbers().n
    )
