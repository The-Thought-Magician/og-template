"""The ingest calls against a real database: refusals, one kept event, and the owner-only
screens."""

import asyncio
import gzip
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.config import Settings
from app.errors import forward
from app.errors.tables_errors import ErrorEvent, ErrorGroup, ErrorProject, ErrorRelease
from app.main import create_app
from app.rate import MINUTE, Window
from tests.reset import empty_tables

KEY = "c" * 32


@pytest.fixture
async def errors_app(tables: None, settings: Settings) -> AsyncIterator[FastAPI]:
    settings.errors_enabled = True
    settings.errors_owner_email = "owner@example.com"
    settings.errors_events_a_minute = 100
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with app.state.sessions.begin() as session:
            await empty_tables(session)
        yield app


@pytest.fixture
async def ingest(errors_app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(errors_app),
        base_url="http://test",
        headers={"Origin": "http://localhost:3000"},
    ) as client:
        yield client


async def _project(app: FastAPI) -> int:
    async with app.state.sessions() as session:
        project = ErrorProject(name="test", public_key=KEY, created_at=datetime.now(UTC))
        session.add(project)
        await session.commit()
        return project.number


def _envelope(event_id: str) -> bytes:
    payload = json.dumps(
        {
            "event_id": event_id,
            "level": "error",
            "exception": {
                "values": [
                    {
                        "type": "ValueError",
                        "value": "bad",
                        "stacktrace": {
                            "frames": [{"filename": "app/x.py", "function": "f", "in_app": True}]
                        },
                    }
                ]
            },
        }
    ).encode()
    head = json.dumps({"type": "event", "length": len(payload)}).encode()
    return b"{}\n" + head + b"\n" + payload + b"\n"


async def test_off_the_ingest_address_is_not_there(client: AsyncClient) -> None:
    response = await client.post(f"/api/{uuid.uuid4()}/envelope/?sentry_key={KEY}", content=b"{}")
    assert response.status_code == 404


async def test_no_key_is_refused(ingest: AsyncClient, errors_app: FastAPI) -> None:
    project = await _project(errors_app)
    response = await ingest.post(f"/api/{project}/envelope/", content=_envelope("a" * 32))
    assert response.status_code == 403
    assert "Send the project key" in response.text


async def test_wrong_key_is_refused(ingest: AsyncClient, errors_app: FastAPI) -> None:
    project = await _project(errors_app)
    response = await ingest.post(
        f"/api/{project}/envelope/?sentry_key={'d' * 32}", content=_envelope("a" * 32)
    )
    assert response.status_code == 403


async def test_unsupported_encoding_is_415(ingest: AsyncClient, errors_app: FastAPI) -> None:
    project = await _project(errors_app)
    response = await ingest.post(
        f"/api/{project}/envelope/?sentry_key={KEY}",
        content=_envelope("a" * 32),
        headers={"Content-Encoding": "zstd"},
    )
    assert response.status_code == 415


async def test_a_body_over_the_limit_is_413(ingest: AsyncClient, errors_app: FastAPI) -> None:
    project = await _project(errors_app)
    errors_app.state.settings.errors_max_body_bytes = 20
    response = await ingest.post(
        f"/api/{project}/envelope/?sentry_key={KEY}", content=_envelope("a" * 32)
    )
    assert response.status_code == 413


async def test_a_bad_envelope_is_400(ingest: AsyncClient, errors_app: FastAPI) -> None:
    project = await _project(errors_app)
    response = await ingest.post(f"/api/{project}/envelope/?sentry_key={KEY}", content=b"{nope\n")
    assert response.status_code == 400


async def test_one_event_is_kept_once_however_often_it_is_sent(
    ingest: AsyncClient, errors_app: FastAPI
) -> None:
    project = await _project(errors_app)
    body = _envelope("e" * 32)
    for _ in range(2):
        response = await ingest.post(f"/api/{project}/envelope/?sentry_key={KEY}", content=body)
        assert response.status_code == 200
        assert response.json() == {"id": "e" * 32}
    async with errors_app.state.sessions() as session:
        groups = await session.scalar(select(func.count()).select_from(ErrorGroup))
        events = await session.scalar(select(func.count()).select_from(ErrorEvent))
        count = await session.scalar(select(ErrorGroup.count))
    assert (groups, events, count) == (1, 1, 1)


async def test_store_address_keeps_one_event(ingest: AsyncClient, errors_app: FastAPI) -> None:
    project = await _project(errors_app)
    body = json.dumps({"event_id": "f" * 32, "message": "hello"}).encode()
    response = await ingest.post(f"/api/{project}/store/?sentry_key={KEY}", content=body)
    assert response.status_code == 200
    assert response.json() == {"id": "f" * 32}


@pytest.mark.parametrize("number", ["0", "999999", "1.5", "abc", "9" * 20, "-1"])
async def test_a_number_that_is_no_project_is_refused_like_an_unknown_one(
    ingest: AsyncClient, errors_app: FastAPI, number: str
) -> None:
    await _project(errors_app)
    response = await ingest.post(f"/api/{number}/envelope/?sentry_key={KEY}", content=b"{}")
    assert response.status_code == 403
    assert response.json() == {"detail": "This project key does not work here."}


async def test_owner_screens_answer_404_to_a_stranger(ingest: AsyncClient) -> None:
    assert (await ingest.get("/api/errors/projects")).status_code == 404
    assert (await ingest.get(f"/api/errors/groups/{uuid.uuid4()}")).status_code == 404


def _envelope_with_payload(payload: bytes) -> bytes:
    head = json.dumps({"type": "event", "length": len(payload)}).encode()
    return b"{}\n" + head + b"\n" + payload + b"\n"


async def test_switched_off_after_start_both_addresses_answer_404(
    ingest: AsyncClient, errors_app: FastAPI
) -> None:
    project = await _project(errors_app)
    errors_app.state.settings.errors_enabled = False
    envelope = await ingest.post(
        f"/api/{project}/envelope/?sentry_key={KEY}", content=_envelope("a" * 32)
    )
    store = await ingest.post(f"/api/{project}/store/?sentry_key={KEY}", content=b"{}")
    assert (envelope.status_code, store.status_code) == (404, 404)


async def test_a_body_with_no_length_over_the_limit_is_413(
    ingest: AsyncClient, errors_app: FastAPI
) -> None:
    project = await _project(errors_app)
    errors_app.state.settings.errors_max_body_bytes = 20

    async def chunks() -> AsyncIterator[bytes]:
        yield b"x" * 15
        yield b"x" * 15

    response = await ingest.post(f"/api/{project}/envelope/?sentry_key={KEY}", content=chunks())
    assert response.status_code == 413


async def test_a_gzip_body_that_unpacks_over_the_limit_is_413(
    ingest: AsyncClient, errors_app: FastAPI
) -> None:
    project = await _project(errors_app)
    errors_app.state.settings.errors_max_inflated_bytes = 50
    response = await ingest.post(
        f"/api/{project}/envelope/?sentry_key={KEY}",
        content=gzip.compress(_envelope("a" * 32)),
        headers={"Content-Encoding": "gzip"},
    )
    assert response.status_code == 413


async def test_events_over_the_project_rate_are_429(
    ingest: AsyncClient, errors_app: FastAPI
) -> None:
    project = await _project(errors_app)
    errors_app.state.errors_limit = Window(1, MINUTE)
    first = await ingest.post(
        f"/api/{project}/envelope/?sentry_key={KEY}", content=_envelope("a" * 32)
    )
    second = await ingest.post(
        f"/api/{project}/envelope/?sentry_key={KEY}", content=_envelope("b" * 32)
    )
    assert first.status_code == 200
    assert second.status_code == 429
    assert "Too many events" in second.text


async def test_an_event_id_that_is_not_text_is_400(
    ingest: AsyncClient, errors_app: FastAPI
) -> None:
    project = await _project(errors_app)
    payload = json.dumps({"event_id": 123, "level": "error"}).encode()
    response = await ingest.post(
        f"/api/{project}/envelope/?sentry_key={KEY}", content=_envelope_with_payload(payload)
    )
    assert response.status_code == 400
    assert "The event_id is not text." in response.text


async def test_an_envelope_event_that_is_not_json_is_400(
    ingest: AsyncClient, errors_app: FastAPI
) -> None:
    project = await _project(errors_app)
    response = await ingest.post(
        f"/api/{project}/envelope/?sentry_key={KEY}",
        content=_envelope_with_payload(b"{nope"),
    )
    assert response.status_code == 400


async def test_a_store_address_without_a_key_is_403(
    ingest: AsyncClient, errors_app: FastAPI
) -> None:
    project = await _project(errors_app)
    response = await ingest.post(f"/api/{project}/store/", content=b"{}")
    assert response.status_code == 403


async def test_a_store_body_that_is_not_json_is_400(
    ingest: AsyncClient, errors_app: FastAPI
) -> None:
    project = await _project(errors_app)
    response = await ingest.post(f"/api/{project}/store/?sentry_key={KEY}", content=b"{nope")
    assert response.status_code == 400


async def test_an_accepted_event_is_sent_on_when_a_forward_address_is_set(
    ingest: AsyncClient, errors_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[tuple[str, bytes]] = []

    async def fake_send(_http: object, dsn: str, body: bytes) -> None:
        sent.append((dsn, body))

    monkeypatch.setattr(forward, "send", fake_send)
    forward_dsn = "https://forward-key@sentry.example.com/9"
    errors_app.state.settings.errors_forward_dsn = forward_dsn
    project = await _project(errors_app)
    body = _envelope("c" * 32)
    response = await ingest.post(f"/api/{project}/envelope/?sentry_key={KEY}", content=body)
    assert response.status_code == 200
    await asyncio.gather(*list(errors_app.state.turns))
    assert sent == [(forward_dsn, body)]


async def test_a_release_is_listed_once_however_often_it_is_sent(
    ingest: AsyncClient, errors_app: FastAPI
) -> None:
    project = await _project(errors_app)
    payload = json.dumps({"event_id": "9" * 32, "level": "error", "release": "2.4.1"}).encode()
    for _ in range(2):
        response = await ingest.post(
            f"/api/{project}/envelope/?sentry_key={KEY}", content=_envelope_with_payload(payload)
        )
        assert response.status_code == 200
    async with errors_app.state.sessions() as session:
        versions = list(await session.scalars(select(ErrorRelease.version)))
    assert versions == ["2.4.1"]
