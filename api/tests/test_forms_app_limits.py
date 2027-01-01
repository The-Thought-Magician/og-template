"""When a form app takes answers: its opening and closing times, its answers in all, the word it
shows when closed, and one answer an email, which a link in the email confirms."""

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from test_tables_books import ok
from test_teams import Join, make_team

from app.config import Settings
from app.forms_app import confirm
from app.forms_app.design import moment
from app.forms_app.pending import CHECK_MAIL, EMAIL_NEEDED, EMAIL_OFF, NOT_SENT
from app.forms_app.state import answers_total, closed_word, count_up, email_key
from app.models import FormAnswerEmail, FormCount, FormPending, TableColumn, TableForm, TableRow
from app.platforms import PlatformError

CLOSED = "Sorry, this form is closed."
LINK = re.compile(r"(https?://\S+#token=(\S+))")


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.forms_enabled = True
    settings.form_key = SecretStr("forms app test key")
    return settings


class Broken:
    async def send(self, email: object) -> None:
        raise PlatformError("test", 500)


def design_with(*questions: dict[str, Any], **settings_: object) -> dict[str, Any]:
    page = {"key": "first", "title": "", "text": "", "questions": list(questions)}
    return {"pages": [page], **settings_}


def text_question(key: str, label: str) -> dict[str, Any]:
    return {"key": key, "kind": "text", "label": label}


EMAIL = {"key": "mail", "kind": "email", "label": "Mail"}


async def setup(join: Join) -> tuple[AsyncClient, str, str, str]:
    ada = await join("ada")
    team = await make_team(ada)
    made = (await ok(ada.post(f"/api/teams/{team}/form-apps", json={"title": "Survey"}))).json()
    return ada, team, made["id"], made["table_id"]


async def change(
    client: AsyncClient, app_id: str, design: dict[str, Any], **extra: object
) -> Response:
    return await client.post(f"/api/form-apps/{app_id}/design", json={"design": design, **extra})


async def token_of(client: AsyncClient, app_id: str) -> str:
    link = (await ok(client.post(f"/api/forms/{app_id}/share"))).json()["link"]
    return str(link.split("#token=")[1])


async def show(client: AsyncClient, token: str) -> dict[str, Any]:
    return (await ok(client.post("/api/forms/show", json={"token": token}))).json()


async def send(client: AsyncClient, token: str, cells: dict[str, object]) -> Response:
    return await client.post("/api/forms/send", json={"token": token, "cells": cells})


def last_link(app: FastAPI) -> str:
    """The token in the last email the app sent."""
    found = LINK.search(app.state.email.sent[-1].text)
    assert found is not None
    return str(found.group(2))


async def column_of(app: FastAPI, table: str, title: str) -> str:
    async with app.state.sessions() as session:
        column = await session.scalar(
            select(TableColumn).where(
                TableColumn.table_id == UUID(table), TableColumn.title == title
            )
        )
    assert column is not None
    return str(column.id)


async def rows_count(app: FastAPI, table: str) -> int:
    async with app.state.sessions() as session:
        return int(
            await session.scalar(
                select(func.count()).select_from(TableRow).where(TableRow.table_id == UUID(table))
            )
            or 0
        )


def when(days: float) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


async def test_a_form_that_opens_later_shows_its_closed_word_and_takes_no_answer(
    join: Join, app: FastAPI
) -> None:
    ada, _, made, table = await setup(join)
    design = design_with(text_question("name", "Name2"), opens_at=when(1), closed_text=CLOSED)
    await ok(change(ada, made, design))
    token = await token_of(ada, made)
    shown = await show(ada, token)
    assert shown["closed"] == CLOSED
    assert shown["design"]["closed_text"] == CLOSED
    refused = await send(ada, token, {await column_of(app, table, "Name2"): "Ada"})
    assert refused.status_code == 409
    assert refused.json()["detail"] == CLOSED
    assert await rows_count(app, table) == 0


async def test_a_form_that_has_closed_shows_the_word_and_takes_no_answer(
    join: Join, app: FastAPI
) -> None:
    ada, _, made, table = await setup(join)
    await ok(
        change(
            ada,
            made,
            design_with(text_question("name", "Name2"), closes_at=when(-1), closed_text=CLOSED),
        )
    )
    token = await token_of(ada, made)
    assert (await show(ada, token))["closed"] == CLOSED
    assert (
        await send(ada, token, {await column_of(app, table, "Name2"): "Ada"})
    ).status_code == 409


async def test_an_open_form_shows_no_closed_word(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join)
    await ok(
        change(
            ada,
            made,
            design_with(text_question("name", "Name2"), opens_at=when(-1), closes_at=when(1)),
        )
    )
    token = await token_of(ada, made)
    shown = await show(ada, token)
    assert "closed" not in shown
    assert shown["design"]["closed_text"] == "This form is closed."


async def test_a_form_closes_after_its_answers_in_all_and_counts_only_app_answers(
    join: Join, app: FastAPI
) -> None:
    ada, _, made, table = await setup(join)
    await ok(
        change(
            ada,
            made,
            design_with(text_question("name", "Name2"), most_answers=2, closed_text=CLOSED),
        )
    )
    token = await token_of(ada, made)
    column = await column_of(app, table, "Name2")
    assert (await send(ada, token, {column: "one"})).status_code == 201
    assert (await send(ada, token, {column: "two"})).status_code == 201
    third = await send(ada, token, {column: "three"})
    assert third.status_code == 409
    assert third.json()["detail"] == CLOSED
    assert (await show(ada, token))["closed"] == CLOSED
    async with app.state.sessions() as session:
        assert await answers_total(session, UUID(made)) == 2


async def test_opening_and_closing_times_must_be_in_order(join: Join, app: FastAPI) -> None:
    ada, _, made, _ = await setup(join)
    response = await change(
        ada, made, design_with(text_question("n", "N"), opens_at=when(2), closes_at=when(1))
    )
    assert response.status_code == 422
    assert "Close after the time it opens." in response.text


async def test_one_answer_an_email_needs_an_email_question(join: Join, app: FastAPI) -> None:
    ada, _, made, _ = await setup(join)
    response = await change(
        ada, made, design_with(text_question("n", "N"), one_answer_an_email=True)
    )
    assert response.status_code == 422
    assert "Ask for an email" in response.text


async def test_one_answer_an_email_needs_email_to_be_on(join: Join, app: FastAPI) -> None:
    ada, _, made, _ = await setup(join)
    app.state.email = None
    response = await change(ada, made, design_with(EMAIL, one_answer_an_email=True))
    assert response.status_code == 422
    assert response.json()["detail"] == EMAIL_OFF


async def test_an_answer_that_needs_a_link_is_kept_until_the_link_is_opened(
    join: Join, app: FastAPI
) -> None:
    ada, _, made, table = await setup(join)
    await ok(change(ada, made, design_with(EMAIL, one_answer_an_email=True)))
    token = await token_of(ada, made)
    mail = await column_of(app, table, "Mail")
    sent = await send(ada, token, {mail: "Ada@Example.com"})
    assert sent.status_code == 201
    assert sent.json()["thanks"] == CHECK_MAIL
    assert await rows_count(app, table) == 0
    [message] = app.state.email.sent[-1:]
    found = LINK.search(message.text)
    assert found is not None and message.to == "Ada@Example.com"
    link_token = found.group(2)
    confirmed = await ok(ada.post("/api/forms/confirm", json={"token": link_token}))
    assert confirmed.status_code == 201
    assert await rows_count(app, table) == 1
    async with app.state.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(FormPending)) == 0
        assert await session.scalar(select(func.count()).select_from(FormAnswerEmail)) == 1
    again = await ada.post("/api/forms/confirm", json={"token": link_token})
    assert again.status_code == 404


async def test_a_second_answer_from_the_same_email_is_thanked_and_not_kept(
    join: Join, app: FastAPI
) -> None:
    ada, _, made, table = await setup(join)
    await ok(change(ada, made, design_with(EMAIL, one_answer_an_email=True)))
    token = await token_of(ada, made)
    mail = await column_of(app, table, "Mail")
    links: list[str] = []
    for _ in range(2):
        await ok(send(ada, token, {mail: "ada@example.com"}))
        links.append(last_link(app))
    await ok(ada.post("/api/forms/confirm", json={"token": links[0]}))
    second = await ok(ada.post("/api/forms/confirm", json={"token": links[1]}))
    assert second.status_code == 201
    assert await rows_count(app, table) == 1


async def test_an_answer_without_an_email_cannot_be_confirmed(join: Join, app: FastAPI) -> None:
    ada, _, made, _ = await setup(join)
    await ok(change(ada, made, design_with(EMAIL, one_answer_an_email=True)))
    token = await token_of(ada, made)
    response = await send(ada, token, {})
    assert response.status_code == 422
    assert response.json()["detail"] == EMAIL_NEEDED


async def test_an_answer_is_refused_when_email_is_turned_off_after_the_form_was_made(
    join: Join, app: FastAPI
) -> None:
    ada, _, made, table = await setup(join)
    await ok(change(ada, made, design_with(EMAIL, one_answer_an_email=True)))
    token = await token_of(ada, made)
    app.state.email = None
    response = await send(ada, token, {await column_of(app, table, "Mail"): "ada@example.com"})
    assert response.status_code == 422
    assert response.json()["detail"] == EMAIL_OFF


async def test_a_link_that_cannot_be_sent_keeps_nothing(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join)
    await ok(change(ada, made, design_with(EMAIL, one_answer_an_email=True)))
    token = await token_of(ada, made)
    app.state.email = Broken()
    response = await send(ada, token, {await column_of(app, table, "Mail"): "ada@example.com"})
    assert response.status_code == 502
    assert response.json()["detail"] == NOT_SENT
    async with app.state.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(FormPending)) == 0


async def test_confirmations_a_day_are_capped_by_the_daily_limit(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join)
    await ok(change(ada, made, design_with(EMAIL, one_answer_an_email=True)))
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(TableForm).where(TableForm.id == UUID(made)).values(daily_limit=1)
        )
    token = await token_of(ada, made)
    mail = await column_of(app, table, "Mail")
    assert (await send(ada, token, {mail: "one@example.com"})).status_code == 201
    response = await send(ada, token, {mail: "two@example.com"})
    assert response.status_code == 409
    assert response.json()["detail"] == "This form takes no more answers today."


async def test_a_confirmation_after_the_form_closed_is_refused(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join)
    await ok(change(ada, made, design_with(EMAIL, one_answer_an_email=True, closed_text=CLOSED)))
    token = await token_of(ada, made)
    await ok(send(ada, token, {await column_of(app, table, "Mail"): "ada@example.com"}))
    link = last_link(app)
    await ok(
        change(
            ada,
            made,
            design_with(EMAIL, one_answer_an_email=True, closed_text=CLOSED, closes_at=when(-1)),
        )
    )
    response = await ada.post("/api/forms/confirm", json={"token": link})
    assert response.status_code == 409
    assert response.json()["detail"] == CLOSED
    assert await rows_count(app, table) == 0


async def test_a_link_to_a_form_that_is_no_longer_open_is_not_valid(
    join: Join, app: FastAPI
) -> None:
    ada, _, made, table = await setup(join)
    await ok(change(ada, made, design_with(EMAIL, one_answer_an_email=True)))
    token = await token_of(ada, made)
    await ok(send(ada, token, {await column_of(app, table, "Mail"): "ada@example.com"}))
    link = last_link(app)
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(TableForm).where(TableForm.id == UUID(made)).values(open=False)
        )
    assert (await ada.post("/api/forms/confirm", json={"token": link})).status_code == 404


async def test_an_expired_link_is_not_valid(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join)
    await ok(change(ada, made, design_with(EMAIL, one_answer_an_email=True)))
    token = await token_of(ada, made)
    await ok(send(ada, token, {await column_of(app, table, "Mail"): "ada@example.com"}))
    link = last_link(app)
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(FormPending).values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
    assert (await ada.post("/api/forms/confirm", json={"token": link})).status_code == 404


async def test_a_link_that_is_not_known_is_not_valid(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    response = await ada.post("/api/forms/confirm", json={"token": "not-a-link"})
    assert response.status_code == 404
    assert response.headers["Cache-Control"] == "no-store"


async def test_an_old_pending_answer_is_removed_by_the_next_one(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join)
    await ok(change(ada, made, design_with(EMAIL, one_answer_an_email=True)))
    token = await token_of(ada, made)
    async with app.state.sessions.begin() as session:
        session.add(
            FormPending(
                token_hash="old",
                form_id=UUID(made),
                address_hash="x",
                cells={},
                expires_at=datetime.now(UTC) - timedelta(days=1),
            )
        )
    await ok(send(ada, token, {await column_of(app, table, "Mail"): "ada@example.com"}))
    async with app.state.sessions() as session:
        assert await session.get(FormPending, "old") is None


def test_the_closed_word_follows_the_times_and_the_cap() -> None:
    now = datetime.now(UTC)
    open_design = {
        "opens_at": None,
        "closes_at": None,
        "most_answers": None,
        "closed_text": "Closed",
    }
    assert closed_word(open_design, 0, now) is None
    assert (
        closed_word({**open_design, "opens_at": (now + timedelta(days=1)).isoformat()}, 0, now)
        == "Closed"
    )
    assert (
        closed_word({**open_design, "closes_at": (now - timedelta(days=1)).isoformat()}, 0, now)
        == "Closed"
    )
    assert (
        closed_word({**open_design, "closes_at": (now + timedelta(days=1)).isoformat()}, 0, now)
        is None
    )
    assert closed_word({**open_design, "most_answers": 3}, 2, now) is None
    assert closed_word({**open_design, "most_answers": 3}, 3, now) == "Closed"
    assert moment(None) is None


def test_an_email_key_ignores_case_and_is_keyed(settings: Settings) -> None:
    assert email_key(settings, "Ada@Example.com") == email_key(settings, "ada@example.com")
    other = settings.model_copy(update={"form_key": SecretStr("another key")})
    assert email_key(settings, "ada@example.com") != email_key(other, "ada@example.com")


async def test_a_count_goes_up_once_for_each_event_of_the_day(join: Join, app: FastAPI) -> None:
    ada, _, made, _ = await setup(join)
    async with app.state.sessions.begin() as session:
        await count_up(session, UUID(made), "answer")
        await count_up(session, UUID(made), "answer")
    async with app.state.sessions() as session:
        assert await session.scalar(select(FormCount.count).where(FormCount.event == "answer")) == 2
        assert await answers_total(session, UUID(made)) == 2


async def test_an_address_waits_for_at_most_three_links_to_one_form(
    join: Join, app: FastAPI
) -> None:
    ada, _, made, table = await setup(join)
    await ok(change(ada, made, design_with(EMAIL, one_answer_an_email=True)))
    token = await token_of(ada, made)
    mail = await column_of(app, table, "Mail")
    for _ in range(3):
        assert (await send(ada, token, {mail: "ada@example.com"})).status_code == 201
    mails = len(app.state.email.sent)
    over = await send(ada, token, {mail: "ADA@example.com"})
    assert over.status_code == 201
    assert over.json()["thanks"] == CHECK_MAIL
    assert len(app.state.email.sent) == mails
    async with app.state.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(FormPending)) == 3


async def test_an_address_waits_for_at_most_ten_links_over_all_forms(
    join: Join, app: FastAPI
) -> None:
    ada, team, _, _ = await setup(join)
    tokens: list[tuple[str, str]] = []
    for number in range(4):
        path = f"/api/teams/{team}/form-apps"
        made = (await ok(ada.post(path, json={"title": f"Form {number}"}))).json()
        await ok(change(ada, made["id"], design_with(EMAIL, one_answer_an_email=True)))
        mail = await column_of(app, made["table_id"], "Mail")
        tokens.append((await token_of(ada, made["id"]), mail))
    mails = len(app.state.email.sent)
    for token, mail in tokens:
        for _ in range(3):
            assert (await send(ada, token, {mail: "ada@example.com"})).status_code == 201
    assert len(app.state.email.sent) - mails == 10
    async with app.state.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(FormPending)) == 10


async def test_a_link_gone_while_the_team_was_locked_is_not_valid(
    join: Join, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada, _, made, table = await setup(join)
    await ok(change(ada, made, design_with(EMAIL, one_answer_an_email=True)))
    token = await token_of(ada, made)
    mail = await column_of(app, table, "Mail")
    await ok(send(ada, token, {mail: "ada@example.com"}))
    link = last_link(app)
    seen: list[str] = []
    waiting = confirm.pending_of

    async def gone_after_the_lock(session: AsyncSession, token_text: str) -> FormPending | None:
        seen.append(token_text)
        return None if len(seen) == 2 else await waiting(session, token_text)

    monkeypatch.setattr(confirm, "pending_of", gone_after_the_lock)
    response = await ada.post("/api/forms/confirm", json={"token": link})
    assert response.status_code == 404
    assert len(seen) == 2
