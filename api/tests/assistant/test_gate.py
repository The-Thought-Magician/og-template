import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from pydantic import BaseModel
from sqlalchemy import select, update
from world import Outside, actions, add_user, mail, new_conversation, rows

from app.assistant.gate import Context, Done, Failed, Gate, Level, Refused, Registry, Tool
from app.assistant.toolbox import toolbox
from app.config import Settings
from app.models import (
    AssistantAction,
    AssistantConversation,
    AssistantEvent,
    AssistantNotice,
    AssistantState,
)
from app.platforms import PlatformError


class Nothing(BaseModel):
    pass


async def run_nothing(context: Context, arguments: dict) -> Done:
    return Done("ran")


def tool(**changes: object) -> Tool:
    values: dict[str, Any] = {"name": "t", "title": "T", "description": "d", "params": Nothing,
                    "level": Level.READ, "run": run_nothing}  # fmt: skip
    values.update(changes)
    return Tool(**values)


EMAIL = {"to": "bob@example.com", "subject": "Hello", "body": "Text"}


def test_a_tool_without_a_level_cannot_be_registered() -> None:
    with pytest.raises(ValueError, match="level"):
        Registry().add(tool(level=None))
    with pytest.raises(ValueError, match="level"):
        Registry().add(tool(level="read"))


def test_a_small_tool_must_say_whether_taint_makes_it_ask() -> None:
    with pytest.raises(ValueError, match="asks_when_tainted"):
        Registry().add(tool(level=Level.SMALL))


def test_two_tools_cannot_share_a_name() -> None:
    registry = Registry()
    registry.add(tool())
    with pytest.raises(ValueError, match="already"):
        registry.add(tool())


def test_the_levels_of_the_tools() -> None:
    levels = {t.name: (str(t.level), t.asks_when_tainted) for t in toolbox().tools()}
    assert levels == {
        "current_time": ("read", None),
        "search_mail": ("read", None),
        "read_mail": ("read", None),
        "send_email": ("ask", None),
        "list_events": ("read", None),
        "create_event": ("small", False),
        "change_event": ("small", False),
        "delete_event": ("ask", None),
        "list_reminders": ("read", None),
        "create_reminder": ("small", True),
        "delete_reminder": ("ask", None),
        "list_notes": ("read", None),
        "save_note": ("small", False),
        "change_note": ("small", False),
        "delete_note": ("ask", None),
        "react": ("read", None),
        "show_reactions": ("read", None),
        "change_reactions": ("small", True),
        "search_gmail": ("read", None),
        "read_gmail_thread": ("read", None),
        "list_gmail_labels": ("read", None),
        "make_gmail_draft": ("small", False),
        "change_gmail_draft": ("small", True),
        "send_gmail_draft": ("ask", None),
        "change_gmail_labels": ("small", True),
        "trash_gmail_thread": ("ask", None),
        "list_google_events": ("read", None),
        "busy_google_calendar": ("read", None),
        "create_google_event": ("small", True),
        "change_google_event": ("small", True),
        "delete_google_event": ("ask", None),
    }


async def test_ask_stores_the_exact_arguments_and_runs_nothing(
    app: FastAPI, gate: Gate, outside: Outside, owner: UUID, chat: UUID
) -> None:
    said = await gate.call(owner, chat, "send_email", EMAIL)
    assert "NOT happened" in said
    [action] = await actions(app)
    assert (action.status, action.asked, action.arguments["body"]) == ("waiting", True, "Text")
    for shown in ("bob@example.com", "Hello", "Text", "me@example.com"):
        assert shown in action.preview
    assert outside.sent == []
    [notice] = await rows(app, AssistantNotice)
    assert notice.action_id == action.id and action.preview in notice.text


async def test_approve_runs_the_stored_arguments_once(
    app: FastAPI, gate: Gate, outside: Outside, owner: UUID, chat: UUID
) -> None:
    await gate.call(owner, chat, "send_email", EMAIL)
    [action] = await actions(app)
    results = await asyncio.gather(
        *(gate.decide(owner, action.id, True) for _ in range(5)), return_exceptions=True
    )
    assert [isinstance(r, Refused) for r in results].count(False) == 1
    [sent] = outside.sent
    assert (sent.to, sent.subject, sent.text) == ("bob@example.com", "Hello", "Text")
    assert (await actions(app))[0].status == "done"


@pytest.mark.parametrize("case", ["refused", "expired", "stopped", "other user"])
async def test_nothing_runs_unless_the_approval_is_open(
    app: FastAPI, gate: Gate, outside: Outside, owner: UUID, chat: UUID, case: str
) -> None:
    await gate.call(owner, chat, "send_email", EMAIL)
    [action] = await actions(app)
    who = owner
    if case == "refused":
        await gate.decide(owner, action.id, False)
    if case == "expired":
        async with app.state.sessions.begin() as session:
            await session.execute(
                update(AssistantAction).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
    if case == "stopped":
        await gate.stop(owner, True)
    if case == "other user":
        who = await add_user(app, "other@example.com")
    with pytest.raises(Refused):
        await gate.decide(who, action.id, True)
    assert outside.sent == []


async def test_an_approval_lasts_a_day(app: FastAPI, gate: Gate, owner: UUID, chat: UUID) -> None:
    before = datetime.now(UTC)
    await gate.call(owner, chat, "send_email", EMAIL)
    [action] = await actions(app)
    assert action.expires_at
    assert (
        timedelta(hours=23, minutes=59)
        < action.expires_at - before
        < timedelta(hours=24, minutes=1)
    )
    await gate.recover(owner, datetime.now(UTC) + timedelta(hours=25))
    assert (await actions(app))[0].status == "expired"


async def test_stop_refuses_every_call(app: FastAPI, gate: Gate, owner: UUID, chat: UUID) -> None:
    await gate.stop(owner, True)
    assert "stopped" in await gate.call(owner, chat, "current_time", {})
    assert (await actions(app))[0].status == "refused"
    await gate.stop(owner, False)
    assert "stopped" not in await gate.call(owner, chat, "current_time", {})


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("no_such_tool", {}),
        ("send_email", {"to": "a@b.com, c@d.com", "subject": "s", "body": "b"}),
        ("send_email", {"to": "bob@example.com", "subject": "s\r\nBcc: e@x.com", "body": "b"}),
        ("send_email", {**EMAIL, "approved": True}),
        ("create_event", {"title": "a\x00", "starts_at": "nonsense"}),
    ],
)
async def test_a_bad_call_is_refused_and_logged(
    app: FastAPI, gate: Gate, outside: Outside, owner: UUID, chat: UUID, name: str, arguments: dict
) -> None:
    assert (await gate.call(owner, chat, name, arguments)).startswith("Refused")
    assert [a.status for a in await actions(app)] == ["refused"]
    assert outside.sent == []


async def test_an_error_inside_the_gate_refuses(
    app: FastAPI, settings: Settings, owner: UUID, chat: UUID
) -> None:
    ran = []

    async def broken(context: Context, params: BaseModel) -> dict:
        raise RuntimeError("secret detail")

    async def run(context: Context, arguments: dict) -> Done:
        ran.append(1)
        return Done("x")

    registry = Registry()
    registry.add(tool(prepare=broken, run=run))
    gate = Gate(app.state.sessions, settings, registry, None)
    said = await gate.call(owner, chat, "t", {})
    assert said.startswith("Refused") and "secret" not in said
    assert ran == []


async def test_a_conversation_of_someone_else_is_refused(
    app: FastAPI, gate: Gate, owner: UUID
) -> None:
    assert (await gate.call(owner, uuid4(), "current_time", {})).startswith("Refused")


@pytest.mark.parametrize(
    ("error", "outside_tool", "status"),
    [
        (Failed("no"), True, "failed"),
        (RuntimeError("boom"), True, "unknown"),
        (RuntimeError("boom"), False, "failed"),
    ],
)
async def test_how_an_error_is_recorded(
    app: FastAPI, settings: Settings, owner: UUID, chat: UUID,
    error: Exception, outside_tool: bool, status: str,
) -> None:  # fmt: skip
    async def run(context: Context, arguments: dict) -> Done:
        raise error

    registry = Registry()
    registry.add(tool(run=run, outside=outside_tool))
    await Gate(app.state.sessions, settings, registry, None).call(owner, chat, "t", {})
    assert (await actions(app))[0].status == status
    assert len(await rows(app, AssistantNotice)) == (status == "unknown")


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (PlatformError("X", 422), "failed"),
        (PlatformError("X", 500), "unknown"),
        (PlatformError("X", code="ReadTimeout"), "unknown"),
    ],
)
async def test_a_send_that_may_have_left_is_unknown(
    app: FastAPI,
    gate: Gate,
    outside: Outside,
    owner: UUID,
    chat: UUID,
    error: Exception,
    status: str,
) -> None:
    outside.error = error
    await gate.call(owner, chat, "send_email", EMAIL)
    [action] = await actions(app)
    await gate.decide(owner, action.id, True)
    assert (await actions(app))[0].status == status


class Crash(BaseException):
    pass


async def test_a_crash_leaves_it_unknown_and_never_runs_it_again(
    app: FastAPI, gate: Gate, outside: Outside, owner: UUID, chat: UUID
) -> None:
    outside.error = Crash()
    await gate.call(owner, chat, "send_email", EMAIL)
    [action] = await actions(app)
    with pytest.raises(Crash):
        await gate.decide(owner, action.id, True)
    assert (await actions(app))[0].status == "running"  # recorded before the send
    await gate.recover(owner, datetime.now(UTC))
    assert (await actions(app))[0].status == "running"  # too young to judge
    await gate.recover(owner, datetime.now(UTC) + timedelta(minutes=2))
    assert (await actions(app))[0].status == "unknown"
    assert "Check before trying again" in (await rows(app, AssistantNotice))[-1].text
    outside.error = None
    with pytest.raises(Refused):
        await gate.decide(owner, action.id, True)
    assert await gate.execute(owner, action.id) is None
    assert outside.sent == []


async def test_recover_leaves_a_live_action_alone(
    app: FastAPI, settings: Settings, owner: UUID, chat: UUID
) -> None:
    release, started = asyncio.Event(), asyncio.Event()

    async def run(context: Context, arguments: dict) -> Done:
        started.set()
        await release.wait()
        return Done("x")

    registry = Registry()
    registry.add(tool(run=run))
    gate = Gate(app.state.sessions, settings, registry, None)
    running = asyncio.create_task(gate.call(owner, chat, "t", {}))
    await started.wait()
    await gate.recover(owner, datetime.now(UTC) + timedelta(hours=1))
    release.set()
    await running
    assert (await actions(app))[0].status == "done"


async def test_stop_between_claim_and_run(
    app: FastAPI, gate: Gate, outside: Outside, owner: UUID, chat: UUID
) -> None:
    await gate.call(owner, chat, "send_email", EMAIL)
    async with app.state.sessions.begin() as session:
        await session.execute(update(AssistantAction).values(status="running"))
    await gate.stop(owner, True)
    [action] = await actions(app)
    assert await gate.execute(owner, action.id) == "failed"
    assert outside.sent == []


async def test_a_tool_that_no_longer_exists_fails(
    app: FastAPI, settings: Settings, gate: Gate, owner: UUID, chat: UUID
) -> None:
    await gate.call(owner, chat, "send_email", EMAIL)
    [action] = await actions(app)
    await Gate(app.state.sessions, settings, Registry(), None).decide(owner, action.id, True)
    assert (await actions(app))[0].status == "failed"


async def test_a_small_tool_that_can_leak_asks_once_taint_is_in(
    app: FastAPI, settings: Settings, owner: UUID
) -> None:
    ran = []

    async def run(context: Context, arguments: dict) -> Done:
        ran.append(1)
        return Done("x")

    registry = Registry()
    registry.add(tool(level=Level.SMALL, asks_when_tainted=True, run=run))
    gate = Gate(app.state.sessions, settings, registry, None)
    await gate.call(owner, await new_conversation(app, owner), "t", {})
    await gate.call(owner, await new_conversation(app, owner, tainted=True), "t", {})
    assert len(ran) == 1
    assert [a.status for a in await actions(app)] == ["done", "waiting"]


async def test_an_untrusted_result_taints_the_conversation_before_it_is_returned(
    app: FastAPI, gate: Gate, owner: UUID, chat: UUID
) -> None:
    await mail(app, b"Subject: hi\r\n\r\nbody")
    await gate.call(owner, chat, "search_mail", {})
    async with app.state.sessions() as session:
        assert await session.scalar(select(AssistantConversation.tainted)) is True


async def test_undo_takes_back_a_small_action_once(
    app: FastAPI, gate: Gate, owner: UUID, chat: UUID
) -> None:
    await gate.call(owner, chat, "create_event", {"title": "Tea", "starts_at": "2030-01-01T10:00"})
    [event] = await rows(app, AssistantEvent)
    await gate.call(
        owner, chat, "change_event",
        {"id": str(event.id), "title": "Coffee", "ends_at": "2030-01-01T11:00"},
    )  # fmt: skip
    made, changed = await actions(app)
    with pytest.raises(Refused):  # changed since it was made
        await gate.undo(owner, made.id)
    await gate.undo(owner, changed.id)
    [event] = await rows(app, AssistantEvent)
    assert (event.title, event.ends_at) == ("Tea", None)
    with pytest.raises(Refused):
        await gate.undo(owner, changed.id)
    await gate.undo(owner, made.id)
    assert await rows(app, AssistantEvent) == []


async def test_there_is_no_undo_for_what_cannot_be_taken_back(
    app: FastAPI, gate: Gate, owner: UUID, chat: UUID
) -> None:
    await gate.call(owner, chat, "current_time", {})
    with pytest.raises(Refused):
        await gate.undo(owner, (await actions(app))[0].id)


async def test_the_state_row_is_made_once(app: FastAPI, gate: Gate, owner: UUID) -> None:
    await asyncio.gather(gate.stop(owner, True), gate.stop(owner, True))
    assert len(await rows(app, AssistantState)) == 1
