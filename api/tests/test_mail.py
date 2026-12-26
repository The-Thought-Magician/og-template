import asyncio
import logging
import runpy
import signal
import smtplib
import ssl
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import mail
from app.config import Settings
from app.models import MailMessage
from app.platforms import PlatformError
from app.platforms.email import smtp
from app.platforms.inbox import Received, Unfetchable

OUR = "hello@mine.example"
TO = "person@inbox.example"
Sessions = async_sessionmaker[AsyncSession]


def raw(subject: str = "s", sender: str = "a@example.com") -> bytes:
    return f"From: {sender}\r\nSubject: {subject}\r\n\r\nsecret body\r\n".encode()


class FakeSource:
    """Holds messages newest first, two to a page."""

    def __init__(self, *ids: str) -> None:
        self.ids = list(ids)
        self.broken: dict[str, Exception] = {}
        self.fetched: list[str] = []
        self.pages_read = 0

    async def pages(self) -> AsyncIterator[list[str]]:
        for start in range(0, len(self.ids), 2):
            self.pages_read += 1
            yield self.ids[start : start + 2]

    async def fetch(self, message_id: str) -> Received:
        if message_id in self.broken:
            raise self.broken[message_id]
        self.fetched.append(message_id)
        return Received(message_id, [OUR], raw(message_id))


class Server:
    def __init__(self) -> None:
        self.sent: list[tuple[str, list[str], bytes, list[str]]] = []
        self.faults: list[Exception] = []
        self.quit_fault: Exception | None = None
        self.timeouts: list[float] = []

    def smtp_class(self) -> type:
        server = self

        class FakeSMTP:
            def __init__(self, host: str, port: int, timeout: float) -> None:
                pass

            def __enter__(self) -> "FakeSMTP":
                return self

            def __exit__(self, *_: object) -> None:
                if server.quit_fault:
                    raise server.quit_fault

            @property
            def sock(self) -> "FakeSMTP":
                return self

            def settimeout(self, seconds: float) -> None:
                server.timeouts.append(seconds)

            def starttls(self, context: ssl.SSLContext) -> None:
                pass

            def login(self, user: str, password: str) -> None:
                pass

            def has_extn(self, name: str) -> bool:
                return name == "8bitmime"

            def sendmail(self, sender: str, to: list[str], data: bytes, options: list[str]) -> None:
                if server.faults:
                    raise server.faults.pop(0)
                server.sent.append((sender, to, data, options))

        return FakeSMTP


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Server:
    server = Server()
    monkeypatch.setattr(smtplib, "SMTP", server.smtp_class())
    return server


@pytest.fixture
def sessions(app: FastAPI) -> Sessions:
    return app.state.sessions


@pytest.fixture
def route() -> mail.Route:
    server = smtp.Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        smtp_host="smtp.example.com",
        smtp_username="test-user",
        smtp_password="test-password",  # pyright: ignore[reportArgumentType]
    )
    return mail.Route(frozenset({OUR}), TO, server)


async def add(sessions: Sessions, source_id: str, data: bytes | None = None, to: str = OUR) -> None:
    await mail.save(sessions, "fake", Received(source_id, [to], data or raw(source_id)))


async def rows(sessions: Sessions) -> dict[str, MailMessage]:
    async with sessions() as session:
        return {row.source_id: row for row in await session.scalars(select(MailMessage))}


async def make_due(sessions: Sessions) -> None:
    async with sessions.begin() as session:
        await session.execute(
            update(MailMessage)
            .where(MailMessage.next_attempt_at.is_not(None))
            .values(next_attempt_at=datetime.now(UTC) - timedelta(minutes=1))
        )


def wait_of(row: MailMessage) -> float:
    assert row.next_attempt_at is not None
    return (row.next_attempt_at - datetime.now(UTC)).total_seconds()


async def test_collect_stores_oldest_first_and_repeating_changes_nothing(
    sessions: Sessions,
) -> None:
    source = FakeSource("c", "b", "a")
    await mail.collect(sessions, "fake", source, asyncio.Event())
    await mail.collect(sessions, "fake", source, asyncio.Event())
    assert source.fetched == ["a", "b", "c"]
    stored = await rows(sessions)
    assert sorted(stored) == ["a", "b", "c"]
    row = stored["a"]
    assert (row.sender, row.subject, row.recipients, row.raw) == (
        "a@example.com",
        "a",
        [OUR],
        raw("a"),
    )
    assert row.forwarded_at is None and row.attempts == 0


async def test_a_recipient_postgres_cannot_hold_is_cleaned(sessions: Sessions) -> None:
    await mail.save(sessions, "fake", Received("a", ["a\0b\ud800@x.example"], b""))
    assert (await rows(sessions))["a"].recipients == ["ab@x.example"]


async def test_collect_stops_at_a_page_it_already_has(sessions: Sessions) -> None:
    source = FakeSource("d", "c", "b", "a")
    await mail.collect(sessions, "fake", source, asyncio.Event())
    source.ids.insert(0, "e")
    source.ids.insert(0, "f")
    source.pages_read = 0
    await mail.collect(sessions, "fake", source, asyncio.Event())
    assert source.pages_read == 2
    assert source.fetched[-2:] == ["e", "f"]


async def test_a_crash_between_two_messages_loses_nothing(sessions: Sessions) -> None:
    source = FakeSource("c", "b", "a")
    source.broken["b"] = PlatformError("Fake", 500)
    with pytest.raises(PlatformError):
        await mail.collect(sessions, "fake", source, asyncio.Event())
    assert sorted(await rows(sessions)) == ["a"]
    del source.broken["b"]
    await mail.collect(sessions, "fake", source, asyncio.Event())
    assert sorted(await rows(sessions)) == ["a", "b", "c"]


async def test_a_message_that_cannot_be_fetched_is_marked_and_the_next_one_goes_on(
    sessions: Sessions, caplog: pytest.LogCaptureFixture
) -> None:
    source = FakeSource("b", "a")
    source.broken["a"] = Unfetchable("Fake", code="TooLarge")
    await mail.collect(sessions, "fake", source, asyncio.Event())
    stored = await rows(sessions)
    assert stored["a"].raw == b"" and stored["a"].next_attempt_at is None
    assert stored["b"].raw == raw("b")
    assert "a cannot be fetched" in caplog.text


@pytest.mark.parametrize("stop_after", ["pages", "fetch"])
async def test_collect_stops_without_leaving_a_gap(sessions: Sessions, stop_after: str) -> None:
    stop = asyncio.Event()
    source = FakeSource("c", "b", "a")
    if stop_after == "pages":
        stop.set()
    else:
        fetch = source.fetch

        async def fetch_then_stop(message_id: str) -> Received:
            stop.set()
            return await fetch(message_id)

        source.fetch = fetch_then_stop
    await mail.collect(sessions, "fake", source, stop)
    assert sorted(await rows(sessions)) == ([] if stop_after == "pages" else ["a"])


async def test_forwards_each_message_once(
    sessions: Sessions, route: mail.Route, server: Server
) -> None:
    await add(sessions, "a", raw("é"))
    await add(sessions, "b")
    await mail.forward(sessions, route, asyncio.Event())
    await mail.forward(sessions, route, asyncio.Event())
    assert [(s, to, options) for s, to, _, options in server.sent] == [
        (OUR, [TO], ["BODY=8BITMIME"]),
        (OUR, [TO], []),
    ]
    assert b"X-Forwarded-By: hello@mine.example" in server.sent[0][2]
    stored = await rows(sessions)
    assert stored["a"].forwarded_at and stored["b"].forwarded_at


async def test_a_large_mail_gets_minutes_to_be_sent_and_answered(
    sessions: Sessions, route: mail.Route, server: Server
) -> None:
    await add(sessions, "a")
    await mail.forward(sessions, route, asyncio.Event())
    assert server.timeouts == [600]


async def test_keeps_but_does_not_forward(
    sessions: Sessions, route: mail.Route, server: Server
) -> None:
    await add(sessions, "other", to="nobody@mine.example")
    await add(sessions, "loop", raw(sender=OUR))
    await mail.forward(sessions, route, asyncio.Event())
    assert server.sent == []
    for row in (await rows(sessions)).values():
        assert row.forwarded_at is None and row.next_attempt_at is None and row.raw


async def test_a_message_that_cannot_be_rewritten_does_not_stop_the_queue(
    sessions: Sessions,
    route: mail.Route,
    server: Server,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await add(sessions, "a", b"poison")
    await add(sessions, "b")
    rewrite = mail.rewrite

    def fail_on_poison(data: bytes, our: str, ours: frozenset[str]) -> bytes | None:
        if data == b"poison":
            raise ValueError("secret body")
        return rewrite(data, our, ours)

    monkeypatch.setattr(mail, "rewrite", fail_on_poison)
    await mail.forward(sessions, route, asyncio.Event())
    assert len(server.sent) == 1
    assert (await rows(sessions))["a"].next_attempt_at is None
    assert "ValueError" in caplog.text and "secret body" not in caplog.text


async def test_the_wait_doubles_to_six_hours_and_ends_after_five_days(
    sessions: Sessions, route: mail.Route, server: Server
) -> None:
    await add(sessions, "a")
    waits = []
    while True:
        server.faults = [smtplib.SMTPServerDisconnected("gone")]
        await mail.forward(sessions, route, asyncio.Event())
        row = (await rows(sessions))["a"]
        if row.next_attempt_at is None:
            break
        waits.append(round(wait_of(row) / 60))
        await make_due(sessions)
    assert waits[:10] == [1, 2, 4, 8, 16, 32, 64, 128, 256, 360]
    assert set(waits[9:]) == {360}
    assert 5 * 24 * 60 <= sum(waits) + 360 < 5 * 24 * 60 + 720
    assert row.forwarded_at is None and server.sent == []


@pytest.mark.parametrize(
    "fault",
    [
        smtplib.SMTPRecipientsRefused({TO: (550, b"no such user")}),
        smtplib.SMTPSenderRefused(553, b"not yours", OUR),
        smtplib.SMTPDataError(554, b"rejected"),
    ],
)
async def test_a_permanent_refusal_is_not_tried_again(
    fault: Exception,
    sessions: Sessions,
    route: mail.Route,
    server: Server,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await add(sessions, "a", raw("secret subject"))
    await add(sessions, "b")
    server.faults = [fault]
    await mail.forward(sessions, route, asyncio.Event())
    stored = await rows(sessions)
    assert stored["a"].next_attempt_at is None and stored["b"].forwarded_at
    for private in (TO, OUR, "a@example.com", "secret", "no such user", "not yours"):
        assert private not in caplog.text


@pytest.mark.parametrize(
    "fault",
    [
        smtplib.SMTPRecipientsRefused({TO: (450, b"later")}),
        smtplib.SMTPAuthenticationError(535, b"bad key"),
        smtplib.SMTPDataError(550, b"Rate limit exceeded"),
        smtplib.SMTPSenderRefused(554, b"Too many requests", OUR),
        smtplib.SMTPResponseException(554, b"no tls"),
        ConnectionRefusedError(111, "refused"),
        UnicodeEncodeError("ascii", "é", 0, 1, "bad"),
    ],
)
async def test_other_failures_are_tried_again(
    fault: Exception, sessions: Sessions, route: mail.Route, server: Server
) -> None:
    await add(sessions, "a")
    server.faults = [fault]
    await mail.forward(sessions, route, asyncio.Event())
    row = (await rows(sessions))["a"]
    assert row.attempts == 1 and 0 < wait_of(row) <= 60


@pytest.mark.parametrize(
    "fault",
    [
        smtplib.SMTPDataError(550, b"You have exceeded your daily email sending quota."),
        smtplib.SMTPRecipientsRefused({TO: (451, b"daily_quota_exceeded")}),
        smtplib.SMTPResponseException(429, "monthly_quota_exceeded"),
    ],
)
async def test_a_quota_error_makes_everything_wait_until_after_midnight_utc(
    fault: Exception, sessions: Sessions, route: mail.Route, server: Server
) -> None:
    await add(sessions, "a")
    await add(sessions, "b")
    await add(sessions, "held", to="nobody@mine.example")
    server.faults = [fault]
    async with sessions.begin() as session:
        await session.execute(
            update(MailMessage).where(MailMessage.source_id == "held").values(next_attempt_at=None)
        )
    await mail.forward(sessions, route, asyncio.Event())
    stored = await rows(sessions)
    midnight = datetime.combine(datetime.now(UTC).date() + timedelta(days=1), datetime.min.time())
    for name in ("a", "b"):
        assert stored[name].next_attempt_at == midnight.replace(tzinfo=UTC, minute=1)
        assert stored[name].attempts == 0
    assert stored["held"].next_attempt_at is None
    assert server.sent == []


async def test_an_error_from_quit_does_not_send_twice(
    sessions: Sessions, route: mail.Route, server: Server
) -> None:
    await add(sessions, "a")
    server.quit_fault = smtplib.SMTPResponseException(421, b"bye")
    await mail.forward(sessions, route, asyncio.Event())
    assert (await rows(sessions))["a"].forwarded_at


async def test_a_row_another_run_holds_is_skipped(
    sessions: Sessions, route: mail.Route, server: Server
) -> None:
    await add(sessions, "a")
    await add(sessions, "b")
    async with sessions.begin() as other:
        await other.execute(text("SELECT id FROM mail_messages WHERE source_id='a' FOR UPDATE"))
        await mail.forward(sessions, route, asyncio.Event())
    assert [data.count(b"Subject: b") for _, _, data, _ in server.sent] == [1]


async def test_two_runs_at_once_send_each_message_once(
    sessions: Sessions, route: mail.Route, server: Server
) -> None:
    for name in "abcd":
        await add(sessions, name)
    await asyncio.gather(
        mail.forward(sessions, route, asyncio.Event()),
        mail.forward(sessions, route, asyncio.Event()),
    )
    assert len(server.sent) == 4


async def test_forward_stops_when_asked(
    sessions: Sessions, route: mail.Route, server: Server
) -> None:
    await add(sessions, "a")
    stop = asyncio.Event()
    stop.set()
    await mail.forward(sessions, route, stop)
    assert server.sent == []


@pytest.fixture
def configured(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("RESEND_API_KEY", "test-key")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_USERNAME", "test-user")
    monkeypatch.setenv("SMTP_PASSWORD", "test-password")
    return settings.model_copy(
        update={
            "inbox_provider": "resend",
            "mail_addresses": f" {OUR.upper()} ,",
            "mail_forward_to": TO,
        }
    )


def use_source(monkeypatch: pytest.MonkeyPatch, source: FakeSource) -> None:
    real = mail.connect

    def connect(feature: str, name: str, http: object, kind: type) -> object:
        return source if feature == "inbox" else real(feature, name, http, kind)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(mail, "connect", connect)


async def test_once_collects_and_forwards(
    sessions: Sessions,
    configured: Settings,
    server: Server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_source(monkeypatch, FakeSource("a"))
    assert await mail.run(configured, asyncio.Event(), once=True) == 0
    assert len(server.sent) == 1
    assert (await rows(sessions))["a"].source == "resend"


@pytest.mark.parametrize(
    ("fault", "logged"),
    [
        (PlatformError("Fake", 503, "Down"), "collect failed: Fake 503 Down"),
        (OSError("secret body"), "collect failed: OSError"),
    ],
)
async def test_a_failed_collect_still_forwards(
    fault: Exception,
    logged: str,
    sessions: Sessions,
    configured: Settings,
    server: Server,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await add(sessions, "old")
    source = FakeSource("a")
    source.broken["a"] = fault
    use_source(monkeypatch, source)
    assert await mail.run(configured, asyncio.Event(), once=True) == 1
    assert len(server.sent) == 1
    assert logged in caplog.text and "secret body" not in caplog.text


async def test_survives_a_database_that_is_away(
    configured: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    use_source(monkeypatch, FakeSource("a"))
    away = configured.model_copy(
        update={"database_url": "postgresql+psycopg://test:test-password@127.0.0.1:1/test"}
    )
    assert await mail.run(away, asyncio.Event(), once=True) == 1
    assert "forward failed: OperationalError" in caplog.text
    assert "test-password" not in caplog.text


async def test_runs_every_interval_until_stopped(
    app: FastAPI, configured: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop = asyncio.Event()
    rounds = []

    class Counting(FakeSource):
        async def pages(self) -> AsyncIterator[list[str]]:
            rounds.append(1)
            if len(rounds) == 2:
                asyncio.get_running_loop().call_soon(stop.set)
            yield []

    use_source(monkeypatch, Counting())
    monkeypatch.setattr(mail, "EVERY", 0.01)
    assert await mail.run(configured, stop, once=False) == 0
    assert len(rounds) >= 2


async def test_a_stop_during_the_pause_ends_the_run_at_once(
    app: FastAPI, configured: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop = asyncio.Event()
    use_source(monkeypatch, FakeSource())
    asyncio.get_running_loop().call_later(0.5, stop.set)
    assert await asyncio.wait_for(mail.run(configured, stop, once=False), 10) == 0


async def test_a_stop_during_a_round_ends_the_run(
    app: FastAPI, configured: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop = asyncio.Event()
    stop.set()
    use_source(monkeypatch, FakeSource())
    assert await mail.run(configured, stop, once=False) == 0


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"inbox_provider": None}, "Set these mail settings: INBOX_PROVIDER."),
        (
            {"mail_addresses": "", "mail_forward_to": None},
            "Set these mail settings: MAIL_ADDRESSES, MAIL_FORWARD_TO.",
        ),
        ({"mail_forward_to": OUR}, "MAIL_FORWARD_TO must not be one of MAIL_ADDRESSES."),
    ],
)
async def test_wrong_settings_stop_the_start(
    change: dict[str, str | None], message: str, configured: Settings
) -> None:
    with pytest.raises(ValueError, match=message):
        await mail.run(configured.model_copy(update=change), asyncio.Event(), once=True)


async def test_main_ends_cleanly_on_sigterm(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run(settings: Settings, stop: asyncio.Event, *, once: bool) -> int:
        signal.raise_signal(signal.SIGTERM)
        await asyncio.wait_for(stop.wait(), 5)
        return int(once)

    monkeypatch.setattr(mail, "run", run)
    assert await mail.main([]) == 0
    assert await mail.main(["--once"]) == 1
    assert logging.getLogger("httpx").level == logging.WARNING


def test_runs_as_a_module(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(coroutine: object) -> int:
        coroutine.close()  # pyright: ignore[reportAttributeAccessIssue]
        return 0

    monkeypatch.setattr(asyncio, "run", fake)
    monkeypatch.setattr("sys.argv", ["mail", "--once"])
    with pytest.warns(RuntimeWarning), pytest.raises(SystemExit) as caught:
        runpy.run_module("app.mail", run_name="__main__")
    assert caught.value.code == 0
