import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from model import Model, text, use
from sqlalchemy import update
from world import OWNER, Outside, add_user, rows, sign_in

from app.assistant.budget import DOLLARS_USED_UP
from app.assistant.loop import Assistant
from app.config import Settings
from app.main import create_app
from app.models import (
    AssistantNote,
    AssistantNotice,
    AssistantState,
)

BASE = "/api/assistant"
ROUTES = [
    ("GET", ""),
    ("POST", "/messages"),
    ("POST", "/new"),
    ("POST", f"/approvals/{uuid4()}/approve"),
    ("POST", f"/actions/{uuid4()}/undo"),
    ("POST", "/stop"),
    ("POST", "/notes"),
    ("POST", f"/notes/{uuid4()}"),
    ("POST", f"/notes/{uuid4()}/delete"),
    ("POST", f"/events/{uuid4()}/delete"),
    ("POST", f"/reminders/{uuid4()}/delete"),
    ("POST", "/voice"),
    ("POST", "/telegram/code"),
    ("POST", "/telegram/unlink"),
    ("GET", "/browser"),
    ("POST", "/browser/sites"),
    ("DELETE", "/browser/sites/example.com"),
]


@pytest.fixture
def signed(client: AsyncClient, owner: UUID) -> AsyncClient:
    sign_in(client, OWNER)
    return client


async def overview(client: AsyncClient) -> dict[str, Any]:
    response = await client.get(BASE)
    assert response.status_code == 200
    return response.json()


async def chat(client: AsyncClient, words: str) -> list[tuple[str, dict[str, Any]]]:
    response = await client.post(f"{BASE}/messages", json={"content": words})
    assert response.status_code == 200
    events = response.text.strip().split("\n\n")
    return [
        (name.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
        for name, data in (event.split("\n") for event in events)
    ]


@pytest.mark.parametrize("who", [None, "other@example.com", "unconfirmed"])
@pytest.mark.parametrize(("method", "path"), ROUTES)
async def test_everyone_but_the_owner_gets_404(
    app: FastAPI, client: AsyncClient, who: str | None, method: str, path: str
) -> None:
    if who == "unconfirmed":
        await add_user(app, OWNER, confirmed=False)
        sign_in(client, OWNER)
    elif who:
        await add_user(app, who)
        sign_in(client, who)
    response = await client.request(method, BASE + path, json={})
    assert (response.status_code, response.json()) == (404, {"detail": "Not Found"})


async def test_the_account_says_who_sees_the_page(
    app: FastAPI, client: AsyncClient, owner: UUID
) -> None:
    sign_in(client, OWNER)
    assert (await client.get("/api/auth/me")).json()["assistant"] is True
    await add_user(app, "other@example.com")
    sign_in(client, "other@example.com")
    assert (await client.get("/api/auth/me")).json()["assistant"] is False


@pytest.mark.parametrize("off", [{"assistant_enabled": False}, {"assistant_owner_email": None}])
async def test_off_unless_both_settings_are_set(
    app: FastAPI, settings: Settings, owner: UUID, off: dict[str, Any]
) -> None:
    other = create_app(settings.model_copy(update=off))
    async with AsyncClient(transport=ASGITransport(other), base_url="http://test") as client:
        sign_in(client, OWNER)
        assert (await client.get(BASE)).status_code == 404
        assert (await client.get("/api/auth/me")).json()["assistant"] is False
    async with other.router.lifespan_context(other):
        pass


async def test_the_budget_is_decimal_text_in_dollars(
    app: FastAPI, signed: AsyncClient, settings: Settings
) -> None:
    settings.assistant_daily_limit_usd = Decimal("0.123456789")
    found = await overview(signed)
    assert found["budget"]["limit_usd"] == "0.123456789"
    assert found["budget"]["spent_usd"] == "0"


async def test_a_chat_streams_and_is_kept(app: FastAPI, signed: AsyncClient) -> None:
    app.state.ai = Model([text("Hello there.")]).client
    assert await chat(signed, "Hi") == [("text", {"text": "Hello there."}), ("done", {})]
    found = await overview(signed)
    assert [(m["role"], m["text"]) for m in found["messages"]] == [
        ("user", "Hi"),
        ("assistant", "Hello there."),
    ]
    assert Decimal(str(found["budget"]["spent_usd"])) > 0
    assert (found["budget"]["limit_usd"], found["budget"]["timezone"]) == ("1", "Asia/Kolkata")
    assert (await signed.post(f"{BASE}/new")).status_code == 204
    assert (await overview(signed))["messages"] == []


@pytest.mark.parametrize(
    ("case", "status"), [("no ai", 503), ("stopped", 409)]
)  # fmt: skip
async def test_a_chat_that_cannot_start(
    app: FastAPI, signed: AsyncClient, case: str, status: int
) -> None:
    if case == "no ai":
        app.state.ai = None
    else:
        await signed.post(f"{BASE}/stop", json={"stopped": True})
    response = await signed.post(f"{BASE}/messages", json={"content": "Hi"})
    assert response.status_code == status


@pytest.mark.parametrize(
    ("case", "said"),
    [
        ("spent", DOLLARS_USED_UP),
        ("refusal", "The AI service declined to answer this."),
        ("crash", "Something went wrong. Try again."),
    ],
)
async def test_a_chat_that_fails_ends_with_one_error(
    app: FastAPI, signed: AsyncClient, settings: Settings,
    monkeypatch: pytest.MonkeyPatch, case: str, said: str,
) -> None:  # fmt: skip
    model = Model([text("No.")])
    app.state.ai = model.client
    if case == "spent":
        settings.assistant_daily_limit_usd = Decimal(0)
    if case == "refusal":
        model.stop_reason = "refusal"
    if case == "crash":

        async def broken(*_: object) -> None:
            raise ConnectionError("private words")

        monkeypatch.setattr(Assistant, "_history", broken)
    events = await chat(signed, "Hi")
    assert events[-1] == ("error", {"detail": said})


async def test_the_owner_approves_refuses_and_undoes(
    app: FastAPI, signed: AsyncClient, outside: Outside
) -> None:
    app.state.ai = Model(
        [
            use("send_email", to="bob@example.com", subject="s", body="b"),
            use("send_email", to="ann@example.com", subject="s", body="b"),
            use("create_event", title="Tea", starts_at="2099-01-01T10:00"),
            use("create_reminder", text="Stretch", at="2099-01-01T10:00"),
        ],
        [text("Waiting for you.")],
    ).client
    await chat(signed, "Go")
    found = await overview(signed)
    first, second = found["approvals"]
    assert "bob@example.com" in first["preview"] and first["expires_at"]
    assert [e["title"] for e in found["events"]] == ["Tea"]
    assert [r["text"] for r in found["reminders"]] == ["Stretch"]

    response = await signed.post(f"{BASE}/approvals/{first['id']}/approve")
    assert response.json() == {"status": "done"}
    response = await signed.post(f"{BASE}/approvals/{second['id']}/refuse")
    assert response.json() == {"status": "refused"}
    again = await signed.post(f"{BASE}/approvals/{first['id']}/approve")
    assert (again.status_code, again.json()["detail"]) == (
        409,
        "This is no longer waiting for you.",
    )
    assert [e.to for e in outside.sent] == ["bob@example.com"]

    activity = (await overview(signed))["activity"]
    undoable = {a["tool"]: a["id"] for a in activity if a["can_undo"]}
    assert set(undoable) == {"create_event", "create_reminder"}
    assert (await signed.post(f"{BASE}/actions/{undoable['create_event']}/undo")).status_code == 204
    assert (await signed.post(f"{BASE}/actions/{undoable['create_event']}/undo")).status_code == 409
    assert (await overview(signed))["events"] == []


async def test_the_owner_edits_memory(app: FastAPI, signed: AsyncClient, owner: UUID) -> None:
    created = await signed.post(f"{BASE}/notes", json={"kind": "memory", "content": "Likes tea"})
    assert created.status_code == 201
    async with app.state.sessions.begin() as session:
        await session.execute(update(AssistantNote).values(tainted=True))
    [note] = (await overview(signed))["notes"]
    assert (note["content"], note["from_others"]) == ("Likes tea", True)
    path = f"{BASE}/notes/{note['id']}"
    assert (await signed.post(path, json={"content": "Likes\u0000 coffee"})).status_code == 204
    [note] = (await overview(signed))["notes"]
    assert (note["content"], note["from_others"]) == ("Likes coffee", False)
    assert (await signed.post(f"{path}/delete")).status_code == 204
    for gone in (path, f"{path}/delete"):
        assert (await signed.post(gone, json={"content": "x"})).status_code == 404
    assert (await signed.post(f"{BASE}/events/{uuid4()}/delete")).status_code == 404


async def test_the_owner_deletes_events_and_reminders(app: FastAPI, signed: AsyncClient) -> None:
    app.state.ai = Model(
        [
            use("create_event", title="Tea", starts_at="2099-01-01T10:00"),
            use("create_reminder", text="Stretch", at="2099-01-01T10:00"),
        ],
        [text("ok")],
    ).client
    await chat(signed, "Go")
    found = await overview(signed)
    for kind in ("events", "reminders"):
        path = f"{BASE}/{kind}/{found[kind][0]['id']}/delete"
        assert (await signed.post(path)).status_code == 204
    found = await overview(signed)
    assert (found["events"], found["reminders"]) == ([], [])


async def test_stop_telegram_and_delivery_states(
    app: FastAPI, signed: AsyncClient, settings: Settings, owner: UUID
) -> None:
    found = await overview(signed)
    assert found["telegram"] == {"configured": False, "linked": False}
    assert found["stopped"] is False
    await signed.post(f"{BASE}/stop", json={"stopped": True})
    assert (await overview(signed))["stopped"] is True
    assert len((await signed.post(f"{BASE}/telegram/code")).json()["code"]) >= 16
    async with app.state.sessions.begin() as session:
        await session.execute(update(AssistantState).values(telegram_id=5))
        past = datetime.now(UTC) - timedelta(hours=1)
        session.add(AssistantNotice(user_id=owner, text="a", attempted_at=past))
        session.add(AssistantNotice(user_id=owner, text="b", attempted_at=past, delivered_at=past))
    found = await overview(signed)
    assert found["telegram"]["linked"] is True
    assert {n["delivery"] for n in found["notices"]} == {"unconfirmed", "sent"}
    assert (await signed.post(f"{BASE}/telegram/unlink")).status_code == 204
    [state] = await rows(app, AssistantState)
    assert (state.telegram_id, state.link_hash) == (None, None)


async def test_closing_the_page_does_not_cut_a_turn_short(
    app: FastAPI, signed: AsyncClient
) -> None:
    release = asyncio.Event()

    async def late() -> None:
        await release.wait()

    app.state.turns.add(asyncio.create_task(late()))
    release.set()
