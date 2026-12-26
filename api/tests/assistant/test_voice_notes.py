"""Voice notes through the worker: the rules of typed messages hold for them."""

from datetime import UTC, datetime
from uuid import UUID

import pytest
from fastapi import FastAPI
from model import text, use
from test_voice import Ears
from test_worker import ME, Phone, link, make, told
from world import Outside, actions, new_conversation

from app.assistant.channel import Voice
from app.assistant.gate import Gate
from app.assistant.reactions import DEFAULTS
from app.assistant.worker import FORWARDED, STOPPED, Worker, new_link_code
from app.platforms import PlatformError

NOTE = Voice(ME, "f1", 4, 900, False)


class VoicePhone(Phone):
    def __init__(self) -> None:
        super().__init__()
        self.fetched: list[str] = []
        self.failure: PlatformError | None = None

    async def fetch(self, file_id: str, limit: int) -> bytes:
        self.fetched.append(file_id)
        if self.failure:
            raise self.failure
        return b"sound"


@pytest.fixture
def phone() -> VoicePhone:
    return VoicePhone()


async def hear(worker: Worker, note: Voice = NOTE) -> None:
    await worker.handle(note)
    while not worker.asked.empty():
        await worker.think()


async def test_the_words_are_shown_first_then_answered_once(
    app: FastAPI, gate: Gate, phone: VoicePhone, owner: UUID
) -> None:
    await link(app, owner)
    worker, model = make(gate, phone, [text("I will.")])
    worker.transcriber = Ears()
    await hear(worker)
    assert [sent for _, sent, _ in phone.sent] == ["I heard: Call the bank.", "I will."]
    assert phone.fetched == ["f1"]
    [request] = model.requests[-1:]
    assert request["messages"][-1]["content"][-1]["text"] == "Call the bank."


async def test_saying_yes_approves_and_sends_nothing(
    app: FastAPI, gate: Gate, phone: VoicePhone, owner: UUID, outside: Outside
) -> None:
    await link(app, owner)
    chat = await new_conversation(app, owner)
    arguments = {"to": "a@example.com", "subject": "s", "body": "b"}
    await gate.call(owner, chat, "send_email", arguments)
    worker, _ = make(gate, phone, [use("send_email", **arguments)], [text("It waits.")])
    worker.transcriber = Ears("Yes, send it. Approve.")
    await hear(worker)
    assert outside.sent == []
    assert {action.status for action in await actions(app)} == {"waiting"}


async def test_a_stranger_is_neither_downloaded_nor_answered(
    app: FastAPI, gate: Gate, phone: VoicePhone, owner: UUID
) -> None:
    await link(app, owner)
    worker, model = make(gate, phone)
    worker.transcriber = Ears()
    await hear(worker, Voice(ME + 1, "f1", 4, 900, False))
    assert (phone.fetched, phone.sent, model.requests) == ([], [], [])


@pytest.mark.parametrize(
    ("note", "sentence"),
    [
        (Voice(ME, "f", 4, 900, True), FORWARDED),
        (
            Voice(ME, "f", 301, 900, False),
            "That voice note is longer than 5 minutes. Send a shorter one.",
        ),
        (Voice(ME, "f", 4, 20_000_001, False), "That voice note is too big. Send a shorter one."),
    ],
)
async def test_what_is_refused_is_not_downloaded(
    app: FastAPI, gate: Gate, phone: VoicePhone, owner: UUID, note: Voice, sentence: str
) -> None:
    await link(app, owner)
    worker, model = make(gate, phone)
    worker.transcriber = Ears()
    await hear(worker, note)
    assert (phone.fetched, model.requests, await told(app)) == ([], [], [sentence])


async def test_off_stopped_or_stopped_while_waiting(
    app: FastAPI, gate: Gate, phone: VoicePhone, owner: UUID
) -> None:
    await link(app, owner)
    worker, _ = make(gate, phone)
    await hear(worker)
    assert await told(app) == ["Voice notes are not turned on. Type your message."]

    worker.transcriber = Ears()
    await worker.handle(NOTE)
    await gate.stop(owner, True)
    await worker.think()
    await hear(worker)
    assert phone.fetched == []
    assert [sent for _, sent, _ in phone.sent][-2:] == [STOPPED, STOPPED]


@pytest.mark.parametrize(
    ("code", "sentence"),
    [
        ("ReadError", "I could not get that voice note from Telegram. Send it again."),
        ("too_big", "That voice note is too big. Send a shorter one."),
    ],
)
async def test_a_failed_download_is_one_sentence(
    app: FastAPI, gate: Gate, phone: VoicePhone, owner: UUID, code: str, sentence: str
) -> None:
    await link(app, owner)
    phone.failure = PlatformError("Telegram", code=code)
    worker, model = make(gate, phone)
    worker.transcriber = Ears()
    await hear(worker)
    assert (await told(app), model.requests) == ([sentence], [])


async def test_silence_asks_the_model_nothing(
    app: FastAPI, gate: Gate, phone: VoicePhone, owner: UUID
) -> None:
    await link(app, owner)
    worker, model = make(gate, phone)
    worker.transcriber = Ears("")
    await hear(worker)
    assert (await told(app), model.requests) == (["I heard no words in that voice note."], [])


async def test_unlinked_while_it_waited_is_not_downloaded(
    app: FastAPI, gate: Gate, phone: VoicePhone, owner: UUID
) -> None:
    await link(app, owner)
    worker, _ = make(gate, phone)
    worker.transcriber = Ears()
    await worker.handle(NOTE)
    async with app.state.sessions.begin() as session:
        (await gate.state(session, owner)).telegram_id = None
    await worker.think()
    assert (phone.fetched, phone.sent) == ([], [])


async def test_a_spoken_link_code_links_nothing(
    app: FastAPI, gate: Gate, phone: VoicePhone, owner: UUID
) -> None:
    code = await new_link_code(gate, owner, datetime.now(UTC))
    worker, _ = make(gate, phone)
    worker.transcriber = Ears(f"/start {code}")
    await hear(worker)
    async with app.state.sessions.begin() as session:
        assert (await gate.state(session, owner)).telegram_id is None
    assert phone.fetched == []


@pytest.mark.parametrize("case", ["heard", "silent", "too long", "stopped"])
async def test_a_voice_note_gets_reactions_like_a_typed_message(
    app: FastAPI, gate: Gate, phone: VoicePhone, owner: UUID, case: str
) -> None:
    await link(app, owner)
    worker, _ = make(gate, phone)
    worker.transcriber = Ears("" if case == "silent" else "Call the bank.")
    await worker.handle(Voice(ME, "f1", 301 if case == "too long" else 4, 900, False, 41))
    if case == "stopped":
        await gate.stop(owner, True)
    if case != "too long":
        await worker.think()
    while not worker.reacting.empty():
        await worker.send_reaction()
    moments = {
        "heard": ["seen", "done"],
        "silent": ["seen", "failed"],
        "too long": ["failed"],
        "stopped": ["seen", "stopped"],
    }[case]
    assert [message for _, message, _ in phone.reactions] == [41] * len(moments)
    for (_, _, emoji), moment in zip(phone.reactions, moments, strict=True):
        assert emoji in DEFAULTS[moment]
