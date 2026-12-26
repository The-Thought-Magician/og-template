"""The Assistant page is told of approvals, notices and the stop switch, from either process."""

import asyncio
from datetime import timedelta
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from live_fake import Silent, use
from model import Model, text
from sqlalchemy import update
from test_worker import NOON, Phone, make, remind
from world import OWNER, Outside, actions, sign_in

from app.assistant import worker as worker_module
from app.assistant.gate import Gate
from app.assistant.toolbox import toolbox
from app.config import Settings
from app.live import Live
from app.models import AssistantAction, AssistantReminder

EMAIL = {"to": "bob@example.com", "subject": "Hello", "body": "Text"}


@pytest.fixture
def platform() -> Silent:
    return Silent()


@pytest.fixture
def gate(app: FastAPI, settings: Settings, outside: Outside, platform: Silent) -> Gate:
    return Gate(app.state.sessions, settings, toolbox(), outside, Live(platform))


def told(platform: Silent, owner: UUID) -> list[str]:
    """The ids that were sent, after checking that they went to the owner and hold nothing else."""
    for channel, event, data in platform.sent:
        assert (channel, event, set(data)) == (
            f"private-user-{owner}",
            "changed",
            {"kind", "id"},
        )
        assert data["kind"] == "assistant"
    sent = [data["id"] for _, _, data in platform.sent]
    platform.sent.clear()
    return sent


async def test_approvals_decisions_stop_and_undo_are_told(
    app: FastAPI, gate: Gate, platform: Silent, owner: UUID, chat: UUID
) -> None:
    await gate.call(owner, chat, "send_email", EMAIL)
    [waiting] = await actions(app)
    assert told(platform, owner) == [str(waiting.id)]
    await gate.decide(owner, waiting.id, False)
    assert told(platform, owner) == [str(waiting.id)]
    await gate.stop(owner, True)
    assert told(platform, owner) == [str(owner)]
    await gate.stop(owner, False)
    told(platform, owner)
    await gate.call(owner, chat, "save_note", {"kind": "note", "content": "milk"})
    note = (await actions(app))[-1]
    assert told(platform, owner) == [str(note.id)]
    await gate.undo(owner, note.id)
    assert told(platform, owner) == [str(note.id)]
    await gate.call(owner, chat, "no_such_tool", {})
    assert told(platform, owner) == [str(owner)]


async def test_recover_tells_only_when_it_changed_something(
    app: FastAPI, gate: Gate, platform: Silent, owner: UUID, chat: UUID
) -> None:
    """The page's own read runs this, so telling every time would make it read for ever."""
    await gate.call(owner, chat, "send_email", EMAIL)
    told(platform, owner)
    await gate.recover(owner, NOON - timedelta(days=10_000))
    assert told(platform, owner) == []
    await gate.recover(owner, NOON)
    assert told(platform, owner) == [str(owner)]
    await gate.recover(owner, NOON)
    assert told(platform, owner) == []
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(AssistantAction).values(status="running", started_at=NOON - timedelta(hours=1))
        )
    await gate.recover(owner, NOON)
    assert told(platform, owner) == [str(owner)]


async def test_reading_the_page_publishes_nothing(
    app: FastAPI, client: AsyncClient, owner: UUID
) -> None:
    platform = use(app, Silent())
    sign_in(client, OWNER)
    for _ in range(2):
        assert (await client.get("/api/assistant")).status_code == 200
    assert platform.sent == []
    assert (await client.post("/api/assistant/stop", json={"stopped": True})).status_code == 204
    assert told(platform, owner) == [str(owner)]


async def test_the_worker_tells_of_every_notice(
    app: FastAPI, gate: Gate, platform: Silent, owner: UUID
) -> None:
    worker, _ = make(gate, Phone(), [text("All well.")])
    await worker.say(owner, "Hello")
    assert told(platform, owner) == [str(owner)]
    await worker.tick(NOON)
    assert told(platform, owner) == []
    await remind(app, owner, NOON)
    await worker.tick(NOON)
    assert told(platform, owner) == [str(owner)]
    await remind(app, owner, NOON, ask_ai=True)
    await worker.scheduled(NOON)
    assert told(platform, owner) == [str(owner)]
    await worker.interrupted()
    assert told(platform, owner) == []
    async with app.state.sessions.begin() as session:
        await session.execute(update(AssistantReminder).values(running_since=NOON))
    await worker.interrupted()
    assert told(platform, owner) == [str(owner)]


async def test_the_worker_connects_the_platform_itself(
    app: FastAPI, settings: Settings, monkeypatch: pytest.MonkeyPatch, owner: UUID
) -> None:
    """It runs as its own process, so nothing is connected for it."""
    monkeypatch.setenv("PUSHER_APP_ID", "1")
    monkeypatch.setenv("PUSHER_KEY", "test-key")
    monkeypatch.setenv("PUSHER_SECRET", "test-secret")
    built: list[Gate] = []

    class Stops(worker_module.Worker):
        async def interrupted(self) -> None:
            built.append(self.gate)
            stop.set()

    stop = asyncio.Event()
    monkeypatch.setattr(worker_module, "Worker", Stops)
    changed = {"realtime_provider": "pusher"}
    assert (
        await worker_module.run(settings.model_copy(update=changed), stop, client=Model().client)
        == 0
    )
    assert built[0].live.platform is not None
