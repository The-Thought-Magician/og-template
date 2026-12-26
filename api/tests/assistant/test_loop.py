from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import httpx2
import pytest
from fastapi import FastAPI
from model import Model, text, use
from sqlalchemy import select
from world import actions

from app.assistant import budget, loop
from app.assistant.gate import UNKNOWN, Gate
from app.assistant.loop import Assistant, Unavailable
from app.config import Settings
from app.models import AssistantConversation, AssistantMessage, AssistantNote


async def run(assistant: Assistant, owner: UUID, chat: UUID, words: str = "Hi") -> str:
    return "".join([piece async for piece in assistant.turn(owner, chat, words)])


async def stored(app: FastAPI) -> list[tuple[str, list[dict[str, object]]]]:
    async with app.state.sessions() as session:
        found = await session.scalars(select(AssistantMessage).order_by(AssistantMessage.position))
        return [(row.role, row.content) for row in found]


async def spent(app: FastAPI, settings: Settings, owner: UUID) -> int:
    async with app.state.sessions() as session:
        return await budget.spent(session, settings, owner, datetime.now(UTC))


def failure(status: int, kind: str) -> httpx2.Response:
    return httpx2.Response(status, json={"type": "error", "error": {"type": kind, "message": "m"}})


async def test_the_request_and_what_is_kept(
    app: FastAPI, gate: Gate, settings: Settings, owner: UUID, chat: UUID
) -> None:
    model = Model([text("One."), use("current_time")], [text("Two.")])
    assert await run(Assistant(gate, model.client), owner, chat) == "One.\n\nTwo."
    first, second = model.requests
    assert (first["model"], first["max_tokens"]) == ("claude-haiku-5-5", loop.MAX_TOKENS)
    assert first["output_config"] == {"effort": "low"}
    assert first["cache_control"] == {"type": "ephemeral"}
    assert [t["name"] for t in first["tools"]][:2] == ["current_time", "search_mail"]
    # What was sent before is sent again unchanged.
    assert second["messages"][: len(first["messages"])] == first["messages"]
    assert [role for role, _ in await stored(app)] == ["user", "assistant", "user", "assistant"]
    # The real usage, cache tokens included, for each of the two calls.
    assert await spent(app, settings, owner) == 2 * (100 * 100 + 40 * 125 + 60 * 10 + 20 * 500)


async def test_the_owner_hears_how_an_approval_ended(
    app: FastAPI, gate: Gate, owner: UUID, chat: UUID
) -> None:
    model = Model(
        [use("send_email", to="bob@example.com", subject="s", body="b")],
        [text("Waiting.")],
        [text("Noted.")],
        [text("Again.")],
    )
    assistant = Assistant(gate, model.client)
    await run(assistant, owner, chat)
    await gate.decide(owner, (await actions(app))[0].id, False)
    await run(assistant, owner, chat, "Well?")
    note = "[Note from the app: send_email is now refused.]"
    assert model.requests[2]["messages"][-1]["content"][0] == {"type": "text", "text": note}
    await run(assistant, owner, chat, "And?")
    assert str(model.requests[3]["messages"]).count(note) == 1


async def test_a_call_cut_off_by_a_crash_is_not_run_again(
    app: FastAPI, gate: Gate, owner: UUID, chat: UUID
) -> None:
    content = [{"type": "tool_use", "id": "t1", "name": "save_note", "input": {"content": "x"}}]
    async with app.state.sessions.begin() as session:
        session.add(AssistantMessage(conversation_id=chat, role="assistant", content=content))
    model = Model([text("I will check.")])
    await run(Assistant(gate, model.client), owner, chat)
    result = model.requests[0]["messages"][1]["content"][0]
    assert (result["tool_use_id"], result["content"]) == ("t1", UNKNOWN)
    async with app.state.sessions() as session:
        assert list(await session.scalars(select(AssistantNote))) == []


async def test_memory_the_owner_can_trust_is_in_the_instructions(
    app: FastAPI, gate: Gate, owner: UUID
) -> None:
    async with app.state.sessions.begin() as session:
        session.add(AssistantNote(user_id=owner, kind="memory", content="Vegetarian"))
        session.add(AssistantNote(user_id=owner, kind="memory", content="EVIL", tainted=True))
        session.add(AssistantNote(user_id=owner, kind="note", content="Just a note"))
    assistant = Assistant(gate, None)
    conversation = await assistant.new_conversation(owner)
    async with app.state.sessions() as session:
        system = (await session.get_one(AssistantConversation, conversation)).system
    assert system.endswith("What you remember about the owner:\n- Vegetarian")


async def test_without_ai(gate: Gate, owner: UUID, chat: UUID) -> None:
    with pytest.raises(Unavailable, match="not set up"):
        await run(Assistant(gate, None), owner, chat)


async def test_one_turn_at_a_time(gate: Gate, owner: UUID, chat: UUID) -> None:
    assistant = Assistant(gate, Model([text("a")]).client)
    first = assistant.turn(owner, chat, "Hi")
    await anext(first)
    with pytest.raises(Unavailable, match="still answering"):
        await run(assistant, owner, chat)
    assert [piece async for piece in first] == []
    assert await run(assistant, owner, chat) == "a"


@pytest.mark.parametrize(
    ("answer", "kept", "said"),
    [
        (failure(400, "invalid_request_error"), False, "could not be reached"),
        (failure(429, "rate_limit_error"), False, "busy"),
        (httpx2.ConnectError("x"), True, "could not be reached"),
        (httpx2.Response(200, content=b""), True, "did not answer"),
        (
            httpx2.Response(
                200,
                content=b'event: error\ndata: {"type":"error","error":'
                b'{"type":"overloaded_error","message":"m"}}\n\n',
                headers={"content-type": "text/event-stream"},
            ),
            True,
            "busy",
        ),
    ],
)
async def test_what_a_failed_call_costs(
    app: FastAPI, gate: Gate, settings: Settings, owner: UUID, chat: UUID,
    answer: httpx2.Response | Exception, kept: bool, said: str,
) -> None:  # fmt: skip
    with pytest.raises(Unavailable, match=said):
        await run(Assistant(gate, Model(answer).client), owner, chat)
    held = budget.worst("claude-haiku-5-5", 1000, loop.MAX_TOKENS)
    assert await spent(app, settings, owner) == (held if kept else 0)


@pytest.mark.parametrize(
    ("reason", "said"),
    [
        ("refusal", "declined"),
        ("max_tokens", "too long"),
        ("pause_turn", "usable answer"),
    ],
)
async def test_an_answer_that_stopped_is_not_kept_or_run(
    app: FastAPI, gate: Gate, owner: UUID, chat: UUID, reason: str, said: str
) -> None:
    model = Model([use("save_note", content="x")])
    model.stop_reason = reason
    with pytest.raises(Unavailable, match=said):
        await run(Assistant(gate, model.client), owner, chat)
    assert await actions(app) == []
    assert [role for role, _ in await stored(app)] == ["user"]


async def test_an_empty_answer_is_not_kept(
    app: FastAPI, gate: Gate, owner: UUID, chat: UUID
) -> None:
    model = Model(lambda _: [])
    assert await run(Assistant(gate, model.client), owner, chat) == ""
    assert [role for role, _ in await stored(app)] == ["user"]


async def test_a_chat_that_grew_too_long_is_not_sent(gate: Gate, owner: UUID, chat: UUID) -> None:
    model = Model()
    model.counted = loop.CHAT_LIMIT + 1
    with pytest.raises(Unavailable, match="new chat"):
        await run(Assistant(gate, model.client), owner, chat)
    assert model.requests == []


async def test_a_model_without_a_price_is_never_called(
    gate: Gate, settings: Settings, owner: UUID, chat: UUID
) -> None:
    settings.assistant_model = "claude-new"
    model = Model()
    with pytest.raises(Unavailable, match="No price"):
        await run(Assistant(gate, model.client), owner, chat)
    assert model.requests == []


async def test_a_failed_token_count_calls_nothing(gate: Gate, owner: UUID, chat: UUID) -> None:
    model = Model()
    model.client = model.client.with_options(
        http_client=httpx2.AsyncClient(
            transport=httpx2.MockTransport(lambda _: failure(500, "api_error"))
        )
    )
    with pytest.raises(Unavailable, match="could not be reached"):
        await run(Assistant(gate, model.client), owner, chat)


async def test_the_limit_can_stop_a_turn_before_or_during_it(
    app: FastAPI, gate: Gate, settings: Settings, owner: UUID, chat: UUID
) -> None:
    settings.assistant_daily_limit_usd = Decimal(0)
    with pytest.raises(budget.Spent):
        await run(Assistant(gate, Model().client), owner, chat)
    assert await stored(app) == []
    # Enough for one call's worst case, and not for a second one after it.
    one = budget.worst("claude-haiku-5-5", 1000, loop.MAX_TOKENS)
    settings.assistant_daily_limit_usd = Decimal(one) / 1_000_000_000
    model = Model([use("current_time")])
    with pytest.raises(Unavailable, match="partway"):
        await run(Assistant(gate, model.client), owner, chat)
    assert len(model.requests) == 1


async def test_it_gives_up_after_too_many_steps(gate: Gate, owner: UUID, chat: UUID) -> None:
    model = Model([use("current_time")])
    with pytest.raises(Unavailable, match="too many steps"):
        await run(Assistant(gate, model.client), owner, chat)
    assert len(model.requests) == loop.MAX_STEPS


@pytest.mark.parametrize("when", ["before", "during"])
async def test_stop_takes_effect_in_a_running_turn(
    app: FastAPI, gate: Gate, owner: UUID, chat: UUID, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    monkeypatch.setattr(loop, "STOP_CHECK", 0)
    model = Model([text("a"), use("save_note", content="x")])
    assistant = Assistant(gate, model.client)
    if when == "before":
        await gate.stop(owner, True)
    turn = assistant.turn(owner, chat, "Hi")
    with pytest.raises(Unavailable, match="stopped"):
        async for _ in turn:
            await gate.stop(owner, True)
    assert await actions(app) == []


async def test_checking_for_stop_leaves_a_running_answer_alone(
    app: FastAPI, gate: Gate, owner: UUID, chat: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loop, "STOP_CHECK", 3600)
    assert await run(Assistant(gate, Model([text("a")]).client), owner, chat) == "a"
    monkeypatch.setattr(loop, "STOP_CHECK", 0)
    assert await run(Assistant(gate, Model([text("b")]).client), owner, chat) == "b"
