import asyncio
import hashlib
import runpy
import signal
import sys
from collections.abc import Sized
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from model import Answer, Model, text, use
from pydantic import SecretStr
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine
from world import OWNER, Outside, actions, add_user, new_conversation, rows

import app.assistant.__main__ as entry
from app.assistant import worker as worker_module
from app.assistant.channel import Event, Pressed, Said
from app.assistant.gate import Failed, Gate
from app.assistant.loop import Assistant
from app.assistant.when import next_after
from app.assistant.worker import USED_UP, Worker, keep_lock, run
from app.config import Settings
from app.models import (
    AssistantConversation,
    AssistantNotice,
    AssistantReminder,
    AssistantState,
    User,
)
from app.platforms import PlatformError

ME = 700
NOON = datetime(2030, 5, 10, 12, tzinfo=UTC)


class Phone:
    """A fake channel."""

    def __init__(self) -> None:
        self.sent: list[tuple[int, str, UUID | None]] = []
        self.answers: list[str] = []
        self.reactions: list[tuple[int, int, str]] = []
        self.reaction_errors: list[Exception] = []
        self.updates: list[tuple[int, Event]] = []
        self.errors: list[Exception] = []
        self.offsets: list[int] = []
        self.changed = asyncio.Event()

    async def reaches(self, found: Sized, count: int) -> None:
        async with asyncio.timeout(5):
            while len(found) < count:
                self.changed.clear()
                await self.changed.wait()

    async def receive(self, offset: int) -> list[tuple[int, Event]]:
        self.offsets.append(offset)
        self.changed.set()
        found = [(number, event) for number, event in self.updates if number >= offset]
        if not found:
            await asyncio.sleep(3600)
        return found

    async def send(self, recipient: int, text: str, approval: UUID | None) -> None:
        if self.errors:
            raise self.errors.pop(0)
        self.sent.append((recipient, text, approval))
        self.changed.set()

    async def fetch(self, file_id: str, limit: int) -> bytes:
        return b""

    async def answer(self, reply_id: str, text: str) -> None:
        self.answers.append(text)

    async def react(self, recipient: int, message_id: int, emoji: str) -> None:
        if self.reaction_errors:
            raise self.reaction_errors.pop(0)
        self.reactions.append((recipient, message_id, emoji))


@pytest.fixture
def phone() -> Phone:
    return Phone()


def make(gate: Gate, phone: Phone | None, *answers: Answer) -> tuple[Worker, Model]:
    model = Model(*answers)
    return Worker(Assistant(gate, model.client), phone), model


async def link(app: FastAPI, owner: UUID) -> None:
    async with app.state.sessions.begin() as session:
        session.add(
            AssistantState(
                user_id=owner, telegram_id=ME, linked_at=datetime(2000, 1, 1, tzinfo=UTC)
            )
        )


async def remind(app: FastAPI, owner: UUID, due: datetime, **more: object) -> None:
    async with app.state.sessions.begin() as session:
        values = {"text": "Water the plants", "starts_at": due, "due_at": due} | more
        session.add(AssistantReminder(user_id=owner, **values))


async def told(app: FastAPI) -> list[str]:
    return [n.text for n in await rows(app, AssistantNotice)]


@pytest.mark.parametrize(
    ("repeat", "start", "after", "expected"),
    [
        ("once", "2030-01-01T09:00", "2030-01-02T00:00", None),
        ("daily", "2030-01-01T09:00", "2030-01-05T09:00", "2030-01-06T09:00"),
        ("weekly", "2030-01-01T09:00", "2030-01-02T00:00", "2030-01-08T09:00"),
        ("monthly", "2030-01-31T09:00", "2030-02-01T00:00", "2030-02-28T09:00"),
        ("monthly", "2030-01-31T09:00", "2030-03-01T00:00", "2030-03-31T09:00"),
        ("monthly", "2030-12-15T09:00", "2030-12-16T00:00", "2031-01-15T09:00"),
    ],
)
def test_the_next_time(
    settings: Settings, repeat: str, start: str, after: str, expected: str | None
) -> None:
    def ist(value: str) -> datetime:
        return datetime.fromisoformat(f"{value}+05:30")

    found = next_after(ist(start), repeat, ist(after), settings)
    assert found == (ist(expected) if expected else None)


async def test_a_reminder_fires_once_even_after_a_restart(
    app: FastAPI, gate: Gate, phone: Phone, owner: UUID
) -> None:
    await link(app, owner)
    await remind(app, owner, NOON)
    worker, _ = make(gate, phone)
    await worker.tick(NOON - timedelta(seconds=1))
    assert phone.sent == []
    await worker.tick(NOON)
    await make(gate, phone)[0].tick(NOON + timedelta(minutes=1))
    assert phone.sent == [(ME, "Reminder: Water the plants", None)]


async def test_a_missed_reminder_is_sent_once_and_says_when_it_was_due(
    app: FastAPI, gate: Gate, phone: Phone, owner: UUID
) -> None:
    await link(app, owner)
    await remind(app, owner, NOON, repeat="daily")
    worker, _ = make(gate, phone)
    await worker.tick(NOON + timedelta(days=3, hours=1))
    [(_, sent, _)] = phone.sent
    assert "It was due Fri 10 May 2030 17:30" in sent
    [reminder] = await rows(app, AssistantReminder)
    assert reminder.due_at == NOON + timedelta(days=4)


@pytest.mark.parametrize(
    ("error", "retried"),
    [
        (PlatformError("Telegram", 429), True),
        (PlatformError("Telegram", code="ConnectError"), True),
        (PlatformError("Telegram", code="ReadTimeout"), False),
        (PlatformError("Telegram", 400), False),
    ],
)
async def test_a_message_that_may_have_arrived_is_not_sent_again(
    app: FastAPI, gate: Gate, phone: Phone, owner: UUID, error: Exception, retried: bool
) -> None:
    await link(app, owner)
    await remind(app, owner, NOON)
    phone.errors = [error]
    worker, _ = make(gate, phone)
    await worker.tick(NOON)
    await worker.tick(NOON)
    assert len(phone.sent) == retried
    [notice] = await rows(app, AssistantNotice)
    assert (notice.delivered_at is not None) == retried


async def test_stop_holds_reminders_and_messages(
    app: FastAPI, gate: Gate, phone: Phone, owner: UUID
) -> None:
    await link(app, owner)
    await remind(app, owner, NOON)
    await remind(app, owner, NOON, ask_ai=True)
    await gate.stop(owner, True)
    worker, model = make(gate, phone)
    await worker.tick(NOON)
    await worker.scheduled(NOON)
    assert (phone.sent, model.requests, await told(app)) == ([], [], [])
    await gate.stop(owner, False)
    await worker.tick(NOON + timedelta(hours=1))
    assert len(phone.sent) == 1


async def test_without_an_owner_or_a_phone_nothing_is_sent(
    app: FastAPI, gate: Gate, phone: Phone
) -> None:
    worker, _ = make(gate, phone)
    await worker.tick(NOON)
    await worker.scheduled(NOON)
    await worker.interrupted()
    await worker.handle(Said(ME, "hi", False))
    owner = await add_user(app, OWNER)
    await remind(app, owner, NOON)
    await worker.tick(NOON)  # not linked, so it waits
    await make(gate, None)[0].tick(NOON)
    assert phone.sent == []
    [notice] = await rows(app, AssistantNotice)
    assert notice.attempted_at is None
    async with app.state.sessions.begin() as session:
        await session.execute(update(User).values(email_confirmed_at=None))
    assert await worker.owner() is None


async def test_a_scheduled_prompt_runs_and_answers(
    app: FastAPI, gate: Gate, phone: Phone, owner: UUID
) -> None:
    await link(app, owner)
    await remind(app, owner, NOON, ask_ai=True, text="Morning summary")
    worker, model = make(gate, phone, [text("All quiet.")])
    await worker.scheduled(NOON)
    await worker.scheduled(NOON)
    assert len(model.requests) == 1
    assert "Morning summary" in str(model.requests[0]["messages"])
    assert phone.sent == [(ME, "Morning summary\n\nAll quiet.", None)]
    [reminder] = await rows(app, AssistantReminder)
    assert (reminder.due_at, reminder.running_since) == (None, None)


async def test_a_scheduled_prompt_from_tainted_words_runs_tainted(
    app: FastAPI, gate: Gate, outside: Outside, owner: UUID
) -> None:
    await remind(app, owner, NOON, ask_ai=True, tainted=True)
    worker, _ = make(
        gate, None, [use("create_reminder", text="x", at="2099-01-01T09:00")], [text("ok")]
    )
    await worker.scheduled(NOON)
    assert [a.status for a in await actions(app)] == ["waiting"]


async def test_a_scheduled_prompt_waits_when_the_money_is_used_up(
    app: FastAPI, gate: Gate, settings: Settings, phone: Phone, owner: UUID
) -> None:
    await link(app, owner)
    settings.assistant_daily_limit_usd = Decimal(0)
    await remind(app, owner, NOON, ask_ai=True)
    await remind(app, owner, NOON)
    worker, model = make(gate, phone)
    for minutes in (0, 11, 22):
        await worker.scheduled(NOON + timedelta(minutes=minutes))
    await worker.scheduled(NOON + timedelta(minutes=23))  # still waiting before the next try
    await worker.tick(NOON)
    assert model.requests == []
    assert await rows(app, AssistantConversation) == []
    assert [sent for _, sent, _ in phone.sent] == [
        "Today's AI limit is used up. Scheduled work waits. Reminders still arrive.",
        "Reminder: Water the plants",
    ]
    settings.assistant_daily_limit_usd = Decimal(1)
    await worker.scheduled(NOON + timedelta(minutes=40))
    assert len(model.requests) == 1


async def test_a_scheduled_prompt_that_fails_says_so_and_is_not_repeated(
    app: FastAPI, gate: Gate, owner: UUID
) -> None:
    await remind(app, owner, NOON, ask_ai=True)
    worker, _ = make(gate, None, RuntimeError("boom"))
    await worker.scheduled(NOON)
    await worker.scheduled(NOON)
    [said] = await told(app)
    assert said.startswith("A scheduled prompt did not finish")


async def test_a_prompt_cut_off_by_a_crash_is_reported_not_rerun(
    app: FastAPI, gate: Gate, owner: UUID
) -> None:
    await remind(app, owner, NOON, ask_ai=True)
    async with app.state.sessions.begin() as session:
        await session.execute(update(AssistantReminder).values(running_since=NOON, due_at=None))
    worker, model = make(gate, None)
    await worker.interrupted()
    await worker.scheduled(NOON)
    [said] = await told(app)
    assert "may not have finished" in said and model.requests == []


async def test_only_a_fresh_code_links_one_account(
    app: FastAPI, gate: Gate, phone: Phone, owner: UUID
) -> None:
    worker, model = make(gate, phone)
    await worker.handle(Said(ME, "guess", False))
    code = await worker_module.new_link_code(gate, owner, datetime.now(UTC) - timedelta(minutes=11))
    await worker.handle(Said(ME, code, False))  # expired
    assert await told(app) == []
    code = await worker_module.new_link_code(gate, owner, datetime.now(UTC))
    await worker.handle(Said(ME, f"/start {code}", False))
    await worker.handle(Said(999, code, False))  # used already
    [state] = await rows(app, AssistantState)
    assert (state.telegram_id, state.link_hash) == (ME, None)
    await worker.handle(Said(999, "delete everything", False))
    assert worker.asked.empty()
    assert model.requests == []


async def test_what_the_owner_says_is_answered(
    app: FastAPI, gate: Gate, phone: Phone, owner: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    await link(app, owner)
    worker, model = make(gate, phone, [text("Hello.")], RuntimeError("boom"))
    await worker.handle(Said(ME, "hi", False))
    await worker.think()
    await worker.handle(Said(ME, "again", False))
    await worker.think()
    assert [sent for _, sent, _ in phone.sent] == ["Hello.", "The AI service could not be reached."]

    async def broken(owner: UUID) -> UUID:
        raise ConnectionError("private words")

    monkeypatch.setattr(
        worker.assistant.__class__, "conversation", lambda self, owner: broken(owner)
    )
    await worker.answer("hi")
    assert phone.sent[-1][1] == "Something went wrong. Try again."
    await worker.handle(Said(ME, "words of someone else", True))
    assert worker.asked.empty() and "forwarded" in phone.sent[-1][1]
    await gate.stop(owner, True)
    await worker.handle(Said(ME, "hi", False))
    await worker.handle(None)
    assert worker.asked.empty() and "stopped" in phone.sent[-1][1]
    assert len(model.requests) == 2


async def test_the_buttons_work_only_for_the_linked_account(
    app: FastAPI, gate: Gate, outside: Outside, phone: Phone, owner: UUID
) -> None:
    await link(app, owner)
    worker, _ = make(
        gate,
        phone,
        [use("send_email", to="bob@example.com", subject="s", body="b")],
        [text("Waiting.")],
    )
    await worker.handle(Said(ME, "email bob", False))
    await worker.think()
    [(action_id)] = [approval for _, _, approval in phone.sent if approval]
    await worker.handle(Pressed(999, action_id, True, "r"))
    assert (outside.sent, phone.answers) == ([], [])
    await worker.handle(Pressed(ME, action_id, True, "r"))
    await worker.handle(Pressed(ME, action_id, True, "r"))
    assert len(outside.sent) == 1
    assert phone.answers == ["Done.", "This is no longer waiting for you."]
    phone.errors = [PlatformError("Telegram", 400)]
    await worker.handle(Pressed(ME, action_id, False, "r"))  # a failed answer is only logged


async def test_a_message_is_taken_once(app: FastAPI, gate: Gate, phone: Phone, owner: UUID) -> None:
    await link(app, owner)
    phone.updates = [(5, Said(ME, "hi", False)), (6, None)]
    worker, _ = make(gate, phone)
    stop = asyncio.Event()
    await worker.poll(stop)
    again, _ = make(gate, phone)
    polling = asyncio.create_task(again.poll(stop))
    await phone.reaches(phone.offsets, 2)
    stop.set()
    await polling
    assert phone.offsets == [1, 7]
    assert (worker.asked.qsize(), again.asked.qsize()) == (1, 0)


async def test_the_process_runs_one_copy_and_stops_cleanly(
    app: FastAPI, settings: Settings, owner: UUID, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    monkeypatch.setattr(worker_module, "EVERY", 0.01)
    await link(app, owner)
    await remind(app, owner, datetime.now(UTC))
    stop = asyncio.Event()
    phone = Phone()
    phone.updates = [(1, Said(ME, "hi", False))]
    model = Model([text("Hello.")])
    first = asyncio.create_task(run(settings, stop, channel=phone, client=model.client))
    await phone.reaches(phone.sent, 2)
    assert await run(settings, asyncio.Event()) == 1
    assert "Another copy" in caplog.text
    stop.set()
    assert await asyncio.wait_for(first, 5) == 0
    stop.clear()
    stop.set()
    assert await run(settings, stop) == 0


async def test_a_step_that_fails_is_tried_again(
    app: FastAPI, settings: Settings, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    monkeypatch.setattr(worker_module, "EVERY", 0.01)
    stop = asyncio.Event()
    rounds = []

    async def tick(self: Worker, now: datetime) -> None:
        rounds.append(1)
        if len(rounds) == 3:
            stop.set()
        raise ConnectionError("private words")

    monkeypatch.setattr(Worker, "tick", tick)
    assert await asyncio.wait_for(run(settings, stop), 5) == 0
    assert "ConnectionError" in caplog.text and "private words" not in caplog.text


async def test_it_needs_to_be_turned_on(settings: Settings) -> None:
    settings.assistant_enabled = False
    assert await run(settings, asyncio.Event()) == 1


def test_the_module_runs_and_stops_on_a_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []

    async def fake(settings: Settings, stop: asyncio.Event) -> int:
        signal.raise_signal(signal.SIGTERM)
        await asyncio.wait_for(stop.wait(), 1)
        seen.append(settings)
        return 0

    monkeypatch.setattr(worker_module, "run", fake)
    # Run it afresh: the module imported above would make runpy warn.
    monkeypatch.delitem(sys.modules, entry.__name__)
    with pytest.raises(SystemExit) as ended:
        runpy.run_module("app.assistant", run_name="__main__")
    assert ended.value.code == 0 and seen


async def test_a_lost_lock_ends_the_process(settings: Settings) -> None:
    engine = create_async_engine(settings.database_url)
    stop = asyncio.Event()
    async with engine.connect() as lock:
        await keep_lock(lock, stop)
        assert not stop.is_set()
        await lock.close()
        with pytest.raises(Exception, match="closed"):
            await keep_lock(lock, stop)
    await engine.dispose()
    assert stop.is_set() and entry.main


async def test_the_token_in_the_settings_makes_the_channel(
    app: FastAPI, settings: Settings
) -> None:
    stop = asyncio.Event()
    stop.set()
    settings.telegram_bot_token = SecretStr("1:test-token")
    assert await run(settings, stop) == 0


async def test_short_answers_may_be_lost_and_the_limit_is_said(
    app: FastAPI, gate: Gate, settings: Settings, phone: Phone, owner: UUID
) -> None:
    await link(app, owner)
    settings.assistant_daily_limit_usd = Decimal(0)
    worker, _ = make(gate, phone)
    await worker.answer("hi")
    assert phone.sent == [(ME, USED_UP, None)]
    await gate.stop(owner, True)
    phone.errors = [PlatformError("Telegram", 500)]
    await worker.handle(Said(ME, "hi", False))
    await make(gate, None)[0].handle(Pressed(ME, uuid4(), True, "r"))
    assert len(phone.sent) == 1


async def test_linking_late_does_not_send_what_happened_before(
    app: FastAPI, gate: Gate, phone: Phone, owner: UUID
) -> None:
    chat = await new_conversation(app, owner)
    email = {"to": "bob@example.com", "subject": "s", "body": "b"}
    await gate.call(owner, chat, "send_email", email)
    await gate.call(owner, chat, "send_email", email | {"subject": "decided"})
    await gate.decide(owner, (await actions(app))[1].id, False)
    async with app.state.sessions.begin() as session:
        session.add(AssistantNotice(user_id=owner, text="old reminder"))
    worker, _ = make(gate, phone)
    code = "code"
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(AssistantState).values(
                link_hash=hashlib.sha256(code.encode()).hexdigest(),
                link_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
    await worker.handle(Said(ME, f"/start {code}", False))
    async with app.state.sessions.begin() as session:
        session.add(AssistantNotice(user_id=owner, text="new reminder"))
    await worker.deliver(owner)
    texts = [text for _, text, _ in phone.sent]
    assert [text.split("\n")[0] for text in texts] == [
        "Approve this?",
        "Telegram is linked to your assistant.",
        "new reminder",
    ]
    assert "decided" not in "".join(texts)


@pytest.mark.parametrize(
    ("error", "said"),
    [(RuntimeError(), "not known whether"), (Failed("x"), "It failed")],
)
async def test_a_press_says_when_the_action_did_not_clearly_work(
    app: FastAPI, gate: Gate, outside: Outside, phone: Phone, owner: UUID,
    error: Exception, said: str,
) -> None:  # fmt: skip
    await link(app, owner)
    chat = await new_conversation(app, owner)
    await gate.call(owner, chat, "send_email", {"to": "b@example.com", "subject": "s", "body": "b"})
    outside.error = error
    [action] = await actions(app)
    await make(gate, phone)[0].handle(Pressed(ME, action.id, True, "r"))
    assert said in phone.answers[0]
