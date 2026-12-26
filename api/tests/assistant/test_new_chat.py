from uuid import UUID

import httpx2
from fastapi import FastAPI
from httpx import AsyncClient
from model import Model, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from world import OWNER, Outside, actions, new_conversation, sign_in

from app.assistant.gate import Gate, Registry
from app.assistant.loop import UPDATED, Assistant
from app.assistant.toolbox import CLOCK, toolbox
from app.config import Settings
from app.models import AssistantConversation


def assistant(settings: Settings, registry: Registry, model: str) -> Assistant:
    changed = settings.model_copy(update={"assistant_model": model})
    # Nothing here reaches the database.
    return Assistant(Gate(async_sessionmaker[AsyncSession](), changed, registry, None), None)


def test_the_mark_of_a_chat_changes_with_the_model_and_the_tools(settings: Settings) -> None:
    fewer = Registry()
    fewer.add(CLOCK)
    mark = assistant(settings, toolbox(), "a").built_with()
    assert mark == assistant(settings, toolbox(), "a").built_with()
    assert len(mark) == 16
    assert mark != assistant(settings, toolbox(), "b").built_with()
    assert mark != assistant(settings, fewer, "a").built_with()


async def ask(assistant: Assistant, owner: UUID, chat: UUID) -> str:
    return "".join([piece async for piece in assistant.turn(owner, chat, "hi")])


async def row(app: FastAPI, chat: UUID) -> AssistantConversation:
    async with app.state.sessions() as session:
        return await session.get_one(AssistantConversation, chat)


async def test_a_chat_from_before_an_update_is_left_and_the_owner_told_once(
    app: FastAPI, gate: Gate, owner: UUID
) -> None:
    old = await new_conversation(app, owner, tainted=True)
    model = Model([text("Fine.")])
    found = Assistant(gate, model.client)
    chat = await found.conversation(owner)
    assert chat != old
    # Nothing of the old messages comes along, only memory from untainted chats.
    assert (await row(app, chat)).tainted is False
    assert await ask(found, owner, chat) == f"{UPDATED}\n\nFine."
    assert await found.conversation(owner) == chat
    assert await ask(found, owner, chat) == "Fine."
    assert len(model.requests[-1]["messages"]) == 3


async def test_the_first_chat_ever_is_not_called_an_update(
    app: FastAPI, gate: Gate, owner: UUID
) -> None:
    found = Assistant(gate, Model([text("Fine.")]).client)
    chat = await found.conversation(owner)
    assert await ask(found, owner, chat) == "Fine."


async def test_what_waits_in_the_old_chat_can_still_be_decided(
    app: FastAPI, gate: Gate, outside: Outside, owner: UUID
) -> None:
    old = await new_conversation(app, owner)
    email = {"to": "bob@example.com", "subject": "s", "body": "b"}
    await gate.call(owner, old, "send_email", email)
    await Assistant(gate, None).conversation(owner)
    [action] = await actions(app)
    assert await gate.decide(owner, action.id, True) == "done"
    assert len(outside.sent) == 1


async def test_the_page_leaves_the_old_chat_until_the_owner_speaks(
    app: FastAPI, client: AsyncClient, owner: UUID
) -> None:
    sign_in(client, OWNER)
    old = await new_conversation(app, owner)
    app.state.ai = Model([text("Fine.")]).client
    assert (await client.get("/api/assistant")).status_code == 200
    async with app.state.sessions() as session:
        assert (await session.get_one(AssistantConversation, old)).built_with == ""
    await client.post("/api/assistant/messages", json={"content": "Hi"})
    found = (await client.get("/api/assistant")).json()
    assert [(m["role"], m["text"]) for m in found["messages"]] == [
        ("user", "Hi"),
        ("assistant", f"{UPDATED}\n\nFine."),
    ]


async def test_an_answer_that_never_came_leaves_the_owner_still_to_be_told(
    app: FastAPI, client: AsyncClient, owner: UUID
) -> None:
    sign_in(client, OWNER)
    await new_conversation(app, owner)
    app.state.ai = Model(httpx2.Response(500, json={}), [text("Fine.")]).client
    await client.post("/api/assistant/messages", json={"content": "Hi"})
    found = (await client.get("/api/assistant")).json()
    assert [(m["role"], m["text"]) for m in found["messages"]] == [("user", "Hi")]
    answer = await client.post("/api/assistant/messages", json={"content": "Again"})
    assert "I started a new chat" in answer.text
