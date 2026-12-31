"""A proposed task becomes a card on a board the person is in, once, in the list they pick."""

from datetime import date
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from test_boards import archive, board_of, lists_of, make_board
from test_meetings_routes import equip, share_with, start_meeting
from test_teams import Join, add, make_team, user_id

from app.config import Settings
from app.inputs import TITLE_LENGTH
from app.meetings.notes import Notes
from app.models import Card, CardPerson, Meeting
from app.teams import NOT_ALLOWED

TASK = "00000000-0000-4000-8000-0000000000aa"
NO_TASK = "That task does not exist."
MADE = "This task already has a card."
NOT_ON_BOARD = "Pick a list of that board."
NO_LIST = "That list does not exist."
ARCHIVED = "That list is archived."


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.meetings_enabled = True
    settings.boards_enabled = True
    return settings


@pytest.fixture
async def owner(join: Join) -> AsyncClient:
    return await join("dana")


async def with_tasks(app: FastAPI, meeting: str, *texts: str) -> None:
    tasks = [
        {
            "id": TASK if index == 0 else f"00000000-0000-4000-8000-00000000000{index}",
            "text": text,
            "who": None,
            "when": None,
        }
        for index, text in enumerate(texts)
    ]
    notes = Notes.model_validate({"summary": "", "decisions": [], "tasks": tasks})
    async with app.state.sessions.begin() as session:
        row = await session.get(Meeting, UUID(meeting))
        assert row is not None
        row.notes = notes.model_dump(mode="json")
        row.notes_state = "ready"


async def place(
    client: AsyncClient, meeting: str, board: str, list_id: str, task: str = TASK
) -> Response:
    return await client.post(
        f"/api/meetings/{meeting}/tasks/{task}/card",
        json={"board_id": board, "list_id": list_id},
    )


async def setup(app: FastAPI, owner: AsyncClient, *texts: str) -> tuple[str, str, str, str]:
    equip(app)
    team = await make_team(owner)
    board = await make_board(owner, team)
    [first_list, *_] = await lists_of(owner, board)
    meeting = await start_meeting(owner)
    await with_tasks(app, meeting, *(texts or ("Book the room",)))
    return team, board, first_list, meeting


async def test_a_task_becomes_a_card_in_the_list_picked(app: FastAPI, owner: AsyncClient) -> None:
    _, board, first_list, meeting = await setup(app, owner)
    response = await place(owner, meeting, board, first_list)
    assert response.status_code == 201
    card_id = response.json()["card_id"]
    cards = (await board_of(owner, board))["cards"]
    [made] = [card for card in cards if card["id"] == card_id]
    assert made["title"] == "Book the room"
    assert made["list_id"] == first_list
    shown = (await owner.get(f"/api/meetings/{meeting}")).json()
    [task] = shown["tasks"]
    assert task["made"] is True
    assert task["card_id"] == card_id


async def test_a_task_makes_one_card_only(app: FastAPI, owner: AsyncClient) -> None:
    _, board, first_list, meeting = await setup(app, owner)
    assert (await place(owner, meeting, board, first_list)).status_code == 201
    again = await place(owner, meeting, board, first_list)
    assert again.status_code == 409
    assert again.json()["detail"] == MADE
    assert len((await board_of(owner, board))["cards"]) == 1


async def test_a_long_task_title_is_cut_to_the_title_length(
    app: FastAPI, owner: AsyncClient
) -> None:
    _, board, first_list, meeting = await setup(app, owner, "x" * 300)
    response = await place(owner, meeting, board, first_list)
    assert response.status_code == 201
    [card] = (await board_of(owner, board))["cards"]
    assert len(card["title"]) == TITLE_LENGTH


async def test_an_unknown_task_or_a_meeting_without_notes_is_a_404(
    app: FastAPI, owner: AsyncClient
) -> None:
    _, board, first_list, meeting = await setup(app, owner)
    unknown = await place(
        owner, meeting, board, first_list, task="00000000-0000-4000-8000-0000000000ff"
    )
    assert unknown.status_code == 404
    assert unknown.json()["detail"] == NO_TASK
    bare = await start_meeting(owner, "No notes")
    no_notes = await place(owner, bare, board, first_list)
    assert no_notes.status_code == 404
    assert no_notes.json()["detail"] == NO_TASK


async def test_the_list_must_be_on_the_board_named(app: FastAPI, owner: AsyncClient) -> None:
    team, board, first_list, meeting = await setup(app, owner)
    other = await make_board(owner, team, "Other")
    [other_list, *_] = await lists_of(owner, other)
    response = await place(owner, meeting, board, other_list)
    assert response.status_code == 422
    assert response.json()["detail"] == NOT_ON_BOARD
    assert (await board_of(owner, board))["cards"] == []


async def test_a_list_of_a_board_in_another_team_is_not_found(
    app: FastAPI, owner: AsyncClient, join: Join
) -> None:
    team, _, _, meeting = await setup(app, owner)
    await share_with(owner, meeting, team)
    mia = await join("mia")
    await add(app, team, "mia", "member")
    other_team = await make_team(owner, "Other team")
    other_board = await make_board(owner, other_team, "Elsewhere")
    [other_list, *_] = await lists_of(owner, other_board)
    response = await place(mia, meeting, other_board, other_list)
    assert response.status_code == 404
    assert response.json()["detail"] == NO_LIST


async def test_a_stranger_cannot_see_the_meeting_to_make_a_card(
    app: FastAPI, owner: AsyncClient, join: Join
) -> None:
    _, board, first_list, meeting = await setup(app, owner)
    stranger = await join("sam")
    response = await place(stranger, meeting, board, first_list)
    assert response.status_code == 404


async def test_a_viewer_of_the_board_cannot_make_the_card(
    app: FastAPI, owner: AsyncClient, join: Join
) -> None:
    team, board, first_list, meeting = await setup(app, owner)
    await share_with(owner, meeting, team)
    viewer = await join("vic")
    await add(app, team, "vic", "viewer")
    response = await place(viewer, meeting, board, first_list)
    assert response.status_code == 403
    assert response.json()["detail"] == NOT_ALLOWED
    assert (await board_of(owner, board))["cards"] == []


async def test_a_member_of_the_team_who_is_not_the_owner_can_make_the_card(
    app: FastAPI, owner: AsyncClient, join: Join
) -> None:
    team, board, first_list, meeting = await setup(app, owner)
    await share_with(owner, meeting, team)
    member = await join("mia")
    await add(app, team, "mia", "member")
    response = await place(member, meeting, board, first_list)
    assert response.status_code == 201


async def test_an_archived_list_takes_no_card(app: FastAPI, owner: AsyncClient) -> None:
    _, board, first_list, meeting = await setup(app, owner)
    await archive(owner, "lists", first_list)
    response = await place(owner, meeting, board, first_list)
    assert response.status_code == 409
    assert response.json()["detail"] == ARCHIVED
    shown = (await owner.get(f"/api/meetings/{meeting}")).json()
    assert shown["tasks"][0]["made"] is False


async def test_a_missing_list_is_said_as_missing(app: FastAPI, owner: AsyncClient) -> None:
    _, board, _, meeting = await setup(app, owner)
    response = await place(owner, meeting, board, "00000000-0000-4000-8000-0000000000ee")
    assert response.status_code == 404
    assert response.json()["detail"] == NO_LIST


async def test_a_card_from_a_task_gets_the_person_and_day_that_matched(
    app: FastAPI, owner: AsyncClient
) -> None:
    _, board, first_list, meeting = await setup(app, owner)
    dana = await user_id(app, "dana")
    matched = {
        "summary": "",
        "decisions": [],
        "tasks": [
            {
                "id": TASK,
                "text": "Book the room",
                "who": {"text": "Dana", "user": str(dana)},
                "when": {"text": "2027-01-08", "day": "2027-01-08"},
            }
        ],
    }
    async with app.state.sessions.begin() as session:
        row = await session.get(Meeting, UUID(meeting))
        assert row is not None
        row.notes = Notes.model_validate(matched).model_dump(mode="json")
    card_id = (await place(owner, meeting, board, first_list)).json()["card_id"]
    async with app.state.sessions() as session:
        person = await session.get(CardPerson, (UUID(card_id), dana))
        card = await session.get(Card, UUID(card_id))
    assert person is not None
    assert card is not None
    assert card.due_at is not None
    assert card.due_at.date() == date(2027, 1, 8)
