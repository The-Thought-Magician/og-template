import asyncio
import json
from collections.abc import AsyncIterator, Callable, MutableMapping
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import httpx2
import pytest
from anthropic import AsyncAnthropic
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from pydantic import BaseModel, model_validator
from sqlalchemy import select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_ai import REPORT, events, failure, message, stream
from test_weather import answers

from app.config import Settings
from app.insights.sources import SOURCES
from app.insights.weather import weather
from app.main import create_app
from app.models import Insight, Message, Usage, User


async def test_routes_exist_only_when_insights_are_enabled(
    client: AsyncClient, settings: Settings
) -> None:
    assert (await client.get("/api/insights/sources")).status_code == 401
    settings.insights_enabled = False
    async with AsyncClient(
        transport=ASGITransport(create_app(settings)), base_url="http://t"
    ) as off:
        for response in (
            await off.get("/api/insights/sources"),
            await off.post("/api/insights", json={}),
            await off.get("/api/insights"),
        ):
            assert response.status_code == 404
            assert response.json() == {"detail": "Not Found"}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.anthropic_api_key = "test"
    return settings


def use_weather(app: FastAPI, handler: Callable[..., Any] | None = None) -> None:
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler or answers()))


def use_ai(app: FastAPI, handler: Callable[..., Any]) -> None:
    app.state.ai = AsyncAnthropic(
        api_key="test",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )


async def used(app: FastAPI) -> int:
    async with app.state.sessions() as session:
        return await session.scalar(select(Usage.used)) or 0


async def stored(app: FastAPI) -> list[Insight]:
    async with app.state.sessions() as session:
        return list(await session.scalars(select(Insight)))


async def create(client: AsyncClient, city: str = "Mumbai", source: str = "weather") -> Response:
    return await client.post("/api/insights", json={"source": source, "params": {"city": city}})


@pytest.fixture
async def member(client: AsyncClient) -> AsyncClient:
    body = {"email": "a@example.com", "password": "password1"}
    assert (await client.post("/api/auth/signup", json=body)).status_code == 201
    return client


async def test_sources_are_described_for_the_form(member: AsyncClient) -> None:
    listed = (await member.get("/api/insights/sources")).json()
    assert {
        "id": "weather",
        "name": "Weather",
        "description": weather.description,
        "fields": [{"name": "city", "label": "City", "placeholder": "Mumbai"}],
        "suggestions": weather.suggestions,
        "notice": weather.notice,
    } in listed


async def test_create_an_insight(app: FastAPI, member: AsyncClient) -> None:
    use_weather(app)
    use_ai(app, message(REPORT.model_dump_json()))
    response = await create(member)
    assert response.status_code == 201
    body = response.json()
    [row] = await stored(app)
    assert body["id"] == str(row.id)
    assert body["source"] == "weather"
    assert body["title"] == "Weather in Mumbai, India"
    assert body["created_at"].endswith("Z")
    assert body["snapshot"] == row.snapshot
    assert len(body["snapshot"]["facts"]) == 42
    assert "Windiest day" in [item["label"] for item in body["snapshot"]["highlights"]]
    keys = {fact["key"] for fact in body["snapshot"]["facts"]}
    assert all(set(item["evidence"]) <= keys for item in body["snapshot"]["highlights"])
    assert body["report"] == REPORT.model_dump()
    assert body["suggestions"] == weather.suggestions
    assert body["notice"] == weather.notice
    assert body["messages"] == []
    assert await used(app) == 1


async def test_clients_are_closed_with_the_app(settings: Settings) -> None:
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        http, ai = app.state.http, app.state.ai
        assert http.timeout == httpx.Timeout(10)
        assert ai.timeout == 120
        assert ai.max_retries == 1
    assert http.is_closed
    assert ai.is_closed()


async def test_no_ai_client_without_a_key(settings: Settings) -> None:
    settings.anthropic_api_key = None
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        assert app.state.ai is None


async def test_unknown_source(app: FastAPI, member: AsyncClient) -> None:
    response = await create(member, source="nope")
    assert response.status_code == 404
    assert response.json() == {"detail": "No source with that name was found."}
    assert await used(app) == 0


@pytest.mark.parametrize(
    ("params", "start"), [({}, "city: Field required"), ({"city": " "}, "city: String should")]
)
async def test_invalid_params(
    app: FastAPI, member: AsyncClient, params: dict[str, str], start: str
) -> None:
    response = await member.post("/api/insights", json={"source": "weather", "params": params})
    assert response.status_code == 422
    assert response.json()["detail"].startswith(start)
    assert await used(app) == 0


async def test_params_rule_that_spans_fields(
    app: FastAPI, member: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Never(BaseModel):
        @model_validator(mode="after")
        def refuse(self) -> "Never":
            raise ValueError("these do not go together")

    monkeypatch.setitem(SOURCES, "never", replace(weather, id="never", params=Never))
    response = await member.post("/api/insights", json={"source": "never", "params": {}})
    assert response.status_code == 422
    assert response.json() == {"detail": "params: Value error, these do not go together"}


async def test_create_without_an_ai_key(app: FastAPI, member: AsyncClient) -> None:
    app.state.ai = None
    response = await create(member)
    assert response.status_code == 503
    assert response.json() == {"detail": "AI is not set up yet."}
    assert await used(app) == 0
    assert (await create(member, city="")).status_code == 422


async def test_daily_limit(app: FastAPI, member: AsyncClient, settings: Settings) -> None:
    settings.free_daily_limit = 0
    assert (await create(member)).status_code == 429
    assert await stored(app) == []


def no_city(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={})


async def test_source_failure_gives_the_unit_back(app: FastAPI, member: AsyncClient) -> None:
    use_weather(app, no_city)
    response = await create(member)
    assert response.status_code == 502
    assert response.json() == {"detail": "No city with that name was found."}
    assert await used(app) == 0


async def test_ai_failure_gives_the_unit_back(app: FastAPI, member: AsyncClient) -> None:
    use_weather(app)
    use_ai(app, failure(529, "overloaded_error"))
    response = await create(member)
    assert response.status_code == 502
    assert response.json() == {"detail": "The AI service is busy. Try again in a minute."}
    assert await used(app) == 0
    assert await stored(app) == []


def crash(_: httpx.Request) -> httpx.Response:
    raise RuntimeError("bug")


async def test_refused_report_costs_a_unit(app: FastAPI, member: AsyncClient) -> None:
    use_weather(app)
    use_ai(app, message(None, "refusal"))
    response = await create(member)
    assert response.status_code == 502
    assert response.json() == {"detail": "The AI service declined to answer this."}
    assert await used(app) == 1


async def test_unexpected_failure_gives_the_unit_back_once(
    app: FastAPI, member: AsyncClient
) -> None:
    use_weather(app)
    use_ai(app, message(REPORT.model_dump_json()))
    assert (await create(member)).status_code == 201
    use_weather(app, crash)
    with pytest.raises(RuntimeError, match="bug"):
        await create(member)
    assert await used(app) == 1


async def test_failed_save_gives_the_unit_back(app: FastAPI, member: AsyncClient) -> None:
    use_weather(app)
    # The database cannot store a NUL character, so the save fails after the AI has answered.
    use_ai(app, message(REPORT.model_copy(update={"summary": "a\x00b"}).model_dump_json()))
    with pytest.raises(DBAPIError):
        await create(member)
    assert await used(app) == 0


@asynccontextmanager
async def one_connection(app: FastAPI) -> AsyncIterator[None]:
    engine = create_async_engine(
        app.state.settings.database_url, pool_size=1, max_overflow=0, pool_timeout=1
    )
    app.state.sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield
    finally:
        await engine.dispose()


class Waiting[Q, A]:
    """A fake service that holds its answer until the test releases it."""

    def __init__(self, handler: Callable[[Q], A]) -> None:
        self.handler = handler
        self.called = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self, request: Q) -> A:
        self.called.set()
        await self.release.wait()
        return self.handler(request)


@pytest.mark.parametrize("slow", ["source", "ai"])
async def test_no_database_connection_is_held_while_creating(
    app: FastAPI, member: AsyncClient, slow: str
) -> None:
    source = Waiting(answers())
    ai = Waiting(message(REPORT.model_dump_json()))
    use_weather(app, source)
    use_ai(app, ai)
    held = source if slow == "source" else ai
    (ai if slow == "source" else source).release.set()
    async with one_connection(app):
        creating = asyncio.create_task(create(member))
        await asyncio.wait_for(held.called.wait(), 2)
        try:
            assert (await member.get("/api/auth/me")).status_code == 200
        finally:
            held.release.set()
            response = await creating
        assert response.status_code == 201


async def made(app: FastAPI, client: AsyncClient) -> dict[str, Any]:
    use_weather(app)
    use_ai(app, message(REPORT.model_dump_json()))
    response = await create(client)
    assert response.status_code == 201
    return response.json()


async def test_open_an_insight(app: FastAPI, member: AsyncClient) -> None:
    insight = await made(app, member)
    response = await member.get(f"/api/insights/{insight['id']}")
    assert response.status_code == 200
    assert response.json() == insight


async def test_only_the_owner_can_open_an_insight(app: FastAPI, member: AsyncClient) -> None:
    insight = await made(app, member)
    other = {"email": "b@example.com", "password": "password1"}
    assert (await member.post("/api/auth/signup", json=other)).status_code == 201
    for insight_id in (insight["id"], str(uuid4()), "nonsense"):
        response = await member.get(f"/api/insights/{insight_id}")
        assert response.status_code == 404
        assert response.json() == {"detail": "No insight with that id was found."}


async def test_an_insight_outlives_its_source(
    app: FastAPI, member: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    insight = await made(app, member)
    monkeypatch.delitem(SOURCES, "weather")
    response = await member.get(f"/api/insights/{insight['id']}")
    assert response.status_code == 200
    assert response.json() == insight | {"suggestions": [], "notice": None}


async def test_times_are_utc_whatever_the_database_uses(app: FastAPI, member: AsyncClient) -> None:
    engine = create_async_engine(
        app.state.settings.database_url, connect_args={"options": "-c timezone=Asia/Kolkata"}
    )
    app.state.sessions = async_sessionmaker(engine, expire_on_commit=False)
    insight = await made(app, member)
    opened = (await member.get(f"/api/insights/{insight['id']}")).json()
    await engine.dispose()
    assert insight["created_at"].endswith("Z")
    assert opened["created_at"] == insight["created_at"]


async def test_list_is_newest_first_and_only_mine(app: FastAPI, member: AsyncClient) -> None:
    mine = [await made(app, member), await made(app, member)]
    async with app.state.sessions.begin() as session:
        owner = await session.scalar(select(User.id))
        start = datetime(2026, 1, 1, tzinfo=UTC)
        session.add_all(
            Insight(
                user_id=owner,
                source="weather",
                snapshot={"title": f"Old {day}"},
                report={},
                created_at=start + timedelta(days=day),
            )
            for day in range(50)
        )
    listed = (await member.get("/api/insights")).json()
    assert len(listed) == 50
    summary = ("id", "source", "title", "created_at")
    assert listed[:2] == [{key: one[key] for key in summary} for one in reversed(mine)]
    assert [one["title"] for one in listed[2:4]] == ["Old 49", "Old 48"]
    other = {"email": "b@example.com", "password": "password1"}
    assert (await member.post("/api/auth/signup", json=other)).status_code == 201
    assert (await member.get("/api/insights")).json() == []


async def ask(client: AsyncClient, insight_id: str, content: str = "Rain?") -> Response:
    return await client.post(f"/api/insights/{insight_id}/messages", json={"content": content})


async def test_question_checks_are_plain_json_errors(
    app: FastAPI, member: AsyncClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    insight_id = (await made(app, member))["id"]

    async def refusal(wanted: str = insight_id, content: str = "Rain?") -> tuple[int, str]:
        response = await ask(member, wanted, content)
        assert response.headers["content-type"] == "application/json"
        return response.status_code, response.json()["detail"]

    assert await refusal(str(uuid4())) == (404, "No insight with that id was found.")
    for content in ("", "  \n ", "x" * 2001):
        status, detail = await refusal(content=content)
        assert (status, detail.split(":")[0]) == (422, "content")
    settings.free_daily_limit = 1
    assert (await refusal())[0] == 429
    app.state.ai = None
    assert await refusal() == (503, "AI is not set up yet.")
    monkeypatch.delitem(SOURCES, "weather")
    assert await refusal() == (
        409,
        "The source of this insight is no longer available, so it cannot answer questions.",
    )
    assert await used(app) == 1


def sent(response: Response) -> list[tuple[str, dict[str, Any]]]:
    found: list[tuple[str, dict[str, Any]]] = []
    for block in response.text.removesuffix("\n\n").split("\n\n"):
        event, data = block.split("\n")
        found.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return found


async def test_answer_streams_and_saves_both_messages(app: FastAPI, member: AsyncClient) -> None:
    insight_id = (await made(app, member))["id"]
    use_ai(app, stream(events("No rain.\n\n", "Stay dry.")))
    response = await ask(member, insight_id, "  Rain?  ")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache, no-transform"
    assert response.headers["x-accel-buffering"] == "no"
    *texts, (last, data) = sent(response)
    assert texts == [("text", {"text": "No rain.\n\n"}), ("text", {"text": "Stay dry."})]
    assert last == "done"
    question, reply = data["messages"]
    assert (question["role"], question["content"]) == ("user", "Rain?")
    assert (reply["role"], reply["content"]) == ("assistant", "No rain.\n\nStay dry.")
    assert question["created_at"].endswith("Z")
    opened = (await member.get(f"/api/insights/{insight_id}")).json()
    assert opened["messages"] == data["messages"]
    assert await used(app) == 2


async def test_the_ai_gets_the_earlier_messages(app: FastAPI, member: AsyncClient) -> None:
    insight_id = (await made(app, member))["id"]
    bodies: list[dict[str, Any]] = []

    def answering(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return stream(events(f"Answer {len(bodies)}"))(request)

    use_ai(app, answering)
    await ask(member, insight_id, "One?")
    await ask(member, insight_id, "Two?")
    assert bodies[1]["messages"][2:] == [
        {"role": "user", "content": "One?"},
        {"role": "assistant", "content": "Answer 1"},
        {"role": "user", "content": "Two?"},
    ]


async def test_no_database_connection_is_held_while_answering(
    app: FastAPI, member: AsyncClient
) -> None:
    insight_id = (await made(app, member))["id"]
    held = Waiting(stream(events("Yes.")))
    use_ai(app, held)
    async with one_connection(app):
        asking = asyncio.create_task(ask(member, insight_id))
        await asyncio.wait_for(held.called.wait(), 2)
        try:
            assert (await member.get("/api/auth/me")).status_code == 200
        finally:
            held.release.set()
            response = await asking
        assert sent(response)[-1][0] == "done"


@pytest.mark.parametrize(
    ("chunks", "detail", "cost"),
    [
        (events(), "The AI service did not give a usable answer. Try again.", 0),
        # The AI did the work here, so giving the unit back would make such questions free.
        (events("No", stop_reason="max_tokens"), "The answer was too long to finish.", 1),
        (events("No", stop_reason="refusal"), "The AI service declined to answer this.", 1),
    ],
)
async def test_failed_answer_saves_nothing(
    app: FastAPI, member: AsyncClient, chunks: list[bytes], detail: str, cost: int
) -> None:
    insight_id = (await made(app, member))["id"]
    use_ai(app, stream(chunks))
    response = await ask(member, insight_id)
    assert sent(response)[-1] == ("error", {"detail": detail})
    assert [name for name, _ in sent(response)].count("error") == 1
    assert await history_of(member, insight_id) == []
    assert await used(app) == 1 + cost


async def history_of(client: AsyncClient, insight_id: str) -> list[dict[str, Any]]:
    return (await client.get(f"/api/insights/{insight_id}")).json()["messages"]


@pytest.mark.parametrize("failing", ["answer", "save"])
async def test_unexpected_error_while_answering(
    app: FastAPI, member: AsyncClient, caplog: pytest.LogCaptureFixture, failing: str
) -> None:
    insight_id = (await made(app, member))["id"]
    if failing == "answer":
        use_ai(app, stream(events("No")[:-3], RuntimeError("secret bug")))
    else:
        # The database cannot store a NUL character, so the save fails.
        use_ai(app, stream(events("No\x00")))
    response = await ask(member, insight_id)
    assert sent(response)[-1] == ("error", {"detail": "Something went wrong. Try again."})
    assert "Could not answer" in caplog.text
    assert await history_of(member, insight_id) == []
    assert await used(app) == 1


@pytest.mark.parametrize("content", ["a\x00b", "a\ud800b"])
async def test_text_the_database_cannot_store_is_refused_up_front(
    app: FastAPI, member: AsyncClient, content: str
) -> None:
    insight_id = (await made(app, member))["id"]
    use_ai(app, stream(events("Yes.")))
    response = await member.post(
        f"/api/insights/{insight_id}/messages",
        content=json.dumps({"content": content}),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert response.json()["detail"].startswith("content: ")
    assert await used(app) == 1


async def disconnect_after_first_text(app: FastAPI, client: AsyncClient, insight_id: str) -> str:
    """Call the app as a server does, and hang up once the first text has arrived."""
    body = json.dumps({"content": "Rain?"}).encode()
    request = client.build_request("POST", f"/api/insights/{insight_id}/messages", content=body)
    request.headers["content-type"] = "application/json"
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": request.url.path,
        "query_string": b"",
        "headers": [(name.lower(), value) for name, value in request.headers.raw],
        "server": ("test", 80),
        "client": ("127.0.0.1", 1),
    }
    incoming = [{"type": "http.request", "body": body, "more_body": False}]
    received = bytearray()
    seen = asyncio.Event()

    async def receive() -> dict[str, Any]:
        if incoming:
            return incoming.pop()
        await seen.wait()
        return {"type": "http.disconnect"}

    async def send(event: MutableMapping[str, Any]) -> None:
        received.extend(event.get("body", b""))
        if b"event: text" in received:
            seen.set()

    await asyncio.wait_for(app(scope, receive, send), 3)
    return received.decode()


async def test_hanging_up_saves_nothing_but_still_costs_a_unit(
    app: FastAPI, member: AsyncClient
) -> None:
    insight_id = (await made(app, member))["id"]
    never = asyncio.Event()
    closed: list[bool] = []

    async def endless() -> AsyncIterator[bytes]:
        try:
            for chunk in events("Some")[:-3]:
                yield chunk
            await never.wait()
        finally:
            closed.append(True)

    headers = {"content-type": "text/event-stream"}
    use_ai(app, lambda _: httpx2.Response(200, headers=headers, content=endless()))
    received = await disconnect_after_first_text(app, member, insight_id)
    assert closed == [True]
    assert "Some" in received
    assert "event: done" not in received and "event: error" not in received
    assert await history_of(member, insight_id) == []
    assert await used(app) == 2


async def test_a_pair_is_not_split_by_another_writer(app: FastAPI, member: AsyncClient) -> None:
    insight_id = (await made(app, member))["id"]
    use_ai(app, stream(events("Mine.")))
    async with app.state.sessions() as other:
        other.add(Message(insight_id=UUID(insight_id), role="user", content="Theirs?"))
        await other.flush()
        asking = asyncio.create_task(ask(member, insight_id, "Mine?"))
        finished, _ = await asyncio.wait({asking}, timeout=0.5)
        other.add(Message(insight_id=UUID(insight_id), role="assistant", content="Theirs."))
        await other.commit()
    await asking
    assert not finished
    assert [message["content"] for message in await history_of(member, insight_id)] == [
        "Theirs?",
        "Theirs.",
        "Mine?",
        "Mine.",
    ]


async def test_a_failed_refund_still_ends_the_stream_with_an_error(
    app: FastAPI,
    member: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    insight_id = (await made(app, member))["id"]
    use_ai(app, stream(events()))

    async def broken(*_: object) -> None:
        raise RuntimeError("database gone")

    monkeypatch.setattr("app.insights.routes.give_back", broken)
    response = await ask(member, insight_id)
    assert sent(response)[-1] == (
        "error",
        {"detail": "The AI service did not give a usable answer. Try again."},
    )
    assert "Could not give the unit back" in caplog.text


async def test_an_insight_saved_before_highlights_still_works(
    app: FastAPI, member: AsyncClient
) -> None:
    insight = await made(app, member)
    old = {name: value for name, value in insight["snapshot"].items() if name != "highlights"}
    async with app.state.sessions.begin() as session:
        await session.execute(update(Insight).values(snapshot=old))
    opened = await member.get(f"/api/insights/{insight['id']}")
    assert opened.json()["snapshot"] == old | {"highlights": []}
    use_ai(app, stream(events("Yes.")))
    assert sent(await ask(member, insight["id"]))[-1][0] == "done"
