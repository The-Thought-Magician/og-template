"""Share links: an owner makes or stops one, and anyone with it reads the board."""

import hashlib
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import update
from test_boards import (
    add_card,
    add_label,
    add_link,
    archive,
    board_of,
    card_of,
    lists_of,
    make_board,
    make_template,
    ok,
    refused,
    upload,
)
from test_files import FakeStorage, use_rustfs
from test_teams import Join, add, make_team, user_id

from app.boards.share import NO_BOARD
from app.config import Settings
from app.models import Board, CardComment
from app.teams import NOT_ALLOWED


@pytest.fixture
def settings(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    use_rustfs(monkeypatch)
    settings.boards_enabled = True
    settings.storage_provider = "rustfs"
    return settings


@pytest.fixture(autouse=True)
def storage(app: FastAPI) -> FakeStorage:
    app.state.storage = FakeStorage()
    return app.state.storage


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def share(client: AsyncClient, board: str) -> str:
    """The link the owner is given, with its token."""
    return (await ok(client.post(f"/api/boards/{board}/share"))).json()["link"]


def token_of(link: str) -> str:
    return link.split("#token=")[1]


async def read(client: AsyncClient, token: str) -> Response:
    return await ok(client.post("/api/shared", json={"token": token}))


async def stored_hash(app: FastAPI, board: str) -> str | None:
    async with app.state.sessions() as session:
        row = await session.get(Board, UUID(board))
    assert row is not None
    return row.share_hash


async def test_an_owner_gets_one_link_and_only_its_hash_is_stored(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    response = await ok(ada.post(f"/api/boards/{board}/share"))
    assert response.status_code == 201
    link = response.json()["link"]
    assert link.startswith("http://localhost:3000/shared#token=")
    token = token_of(link)
    assert len(token) == 43
    assert await stored_hash(app, board) == digest(token)
    assert (await board_of(ada, board))["shared"] is True
    assert token not in (await ok(ada.get(f"/api/boards/{board}"))).text


async def test_making_a_link_again_replaces_the_old_one(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    first = token_of(await share(ada, board))
    second = token_of(await share(ada, board))
    assert first != second
    assert await stored_hash(app, board) == digest(second)


@pytest.mark.parametrize("role", ["member", "viewer"])
async def test_only_an_owner_makes_or_stops_a_link(
    app: FastAPI, join: Join, client: AsyncClient, role: str
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    board = await make_board(ada, team)
    mia = await join("mia")
    await add(app, team, "mia", role)
    await refused(mia.post(f"/api/boards/{board}/share"), 403, NOT_ALLOWED)
    await refused(mia.delete(f"/api/boards/{board}/share"), 403, NOT_ALLOWED)
    assert (await client.post(f"/api/boards/{board}/share")).status_code == 401
    assert (await client.delete(f"/api/boards/{board}/share")).status_code == 401


async def test_someone_outside_the_team_finds_no_board(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    ola = await join("ola")
    await refused(ola.post(f"/api/boards/{board}/share"), 404, NO_BOARD)
    await refused(ola.delete(f"/api/boards/{board}/share"), 404, NO_BOARD)


async def test_an_unknown_board_finds_no_board(join: Join) -> None:
    ada = await join("ada")
    missing = str(uuid4())
    await refused(ada.post(f"/api/boards/{missing}/share"), 404, NO_BOARD)
    await refused(ada.delete(f"/api/boards/{missing}/share"), 404, NO_BOARD)


async def test_a_template_cannot_be_shared(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    await make_template(app, board)
    await refused(ada.post(f"/api/boards/{board}/share"), 409, "A template cannot be shared.")
    assert await stored_hash(app, board) is None


async def test_stopping_switches_the_link_off_and_can_be_repeated(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    await share(ada, board)
    await ok(ada.delete(f"/api/boards/{board}/share"))
    assert await stored_hash(app, board) is None
    assert (await board_of(ada, board))["shared"] is False
    await ok(ada.delete(f"/api/boards/{board}/share"))
    assert await stored_hash(app, board) is None


async def test_the_board_is_read_without_signing_in_and_never_cached(
    client: AsyncClient, join: Join
) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada), "Plan")
    response = await read(client, token_of(await share(ada, board)))
    assert response.headers["cache-control"] == "no-store"
    assert set(response.json()) == {"title", "colour", "lists", "labels", "cards"}
    assert (response.json()["title"], response.json()["colour"]) == ("Plan", "blue")


async def test_the_answer_holds_only_what_is_shared(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada = await join("ada")
    await ok(ada.post("/api/auth/name", json={"name": "Ada"}))
    team = await make_team(ada)
    board = await make_board(ada, team, "Plan")
    to_do, doing, done = await lists_of(ada, board)
    bug = await add_label(ada, board, "Bug")
    card = await add_card(ada, to_do, "Ship")
    await add_card(ada, doing, "Hidden")
    await archive(ada, "lists", doing)
    await archive(ada, "cards", await add_card(ada, to_do, "Gone"))
    await ok(
        ada.post(
            f"/api/cards/{card}",
            json={"description": "Write the plan", "due_at": "2027-01-02T09:00:00Z"},
        )
    )
    await ok(ada.post(f"/api/cards/{card}/labels/{bug}"))
    await ok(ada.post(f"/api/cards/{card}/people/{await user_id(app, 'ada')}"))
    checklist = (
        await ok(ada.post(f"/api/cards/{card}/checklists", json={"title": "Steps"}))
    ).json()
    one = (
        await ok(ada.post(f"/api/checklists/{checklist['id']}/items", json={"text": "One"}))
    ).json()
    await ok(ada.post(f"/api/checklists/{checklist['id']}/items", json={"text": "Two"}))
    await ok(ada.post(f"/api/items/{one['id']}", json={"done": True}))
    await ok(ada.post(f"/api/cards/{card}/comments", json={"text": "Looks good"}))
    await add_link(app, card)
    await ok(ada.post(f"/api/cards/{card}/files", json={"file_id": await upload(app, ada)}))

    answer = await read(client, token_of(await share(ada, board)))
    seen = await card_of(ada, card)
    assert answer.json() == {
        "title": "Plan",
        "colour": "blue",
        "lists": [{"id": to_do, "title": "To do"}, {"id": done, "title": "Done"}],
        "labels": [{"id": bug, "name": "Bug", "colour": "red"}],
        "cards": [
            {
                "id": card,
                "list_id": to_do,
                "title": "Ship",
                "description": "Write the plan",
                "due_at": seen["due_at"],
                "due_done": False,
                "label_ids": [bug],
                "people": ["Ada"],
                "checklists": [
                    {
                        "title": "Steps",
                        "items": [
                            {"text": "One", "done": True},
                            {"text": "Two", "done": False},
                        ],
                    }
                ],
                "comments": [
                    {
                        "name": "Ada",
                        "text": "Looks good",
                        "created_at": seen["comments"][0]["created_at"],
                    }
                ],
                "links": [{"name": "Spec", "url": "https://example.com/spec"}],
                "files": 1,
            }
        ],
    }
    assert "notes.txt" not in answer.text


async def test_people_and_comments_show_a_name_or_a_role(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada = await join("ada")
    await ok(ada.post("/api/auth/name", json={"name": "Ada"}))
    mia = await join("mia")
    lee = await join("lee")
    await ok(lee.post("/api/auth/name", json={"name": "Lee"}))
    team = await make_team(ada)
    await add(app, team, "mia", "member")
    await add(app, team, "lee", "member")
    board = await make_board(ada, team)
    card = await add_card(ada, (await lists_of(ada, board))[0])
    await ok(ada.post(f"/api/cards/{card}/people/{await user_id(app, 'ada')}"))
    await ok(ada.post(f"/api/cards/{card}/people/{await user_id(app, 'mia')}"))
    await ok(ada.post(f"/api/cards/{card}/comments", json={"text": "Named"}))
    await ok(mia.post(f"/api/cards/{card}/comments", json={"text": "Nameless"}))
    await ok(lee.post(f"/api/cards/{card}/comments", json={"text": "Gone"}))
    await ok(ada.post(f"/api/cards/{card}/comments", json={"text": "Orphan"}))
    await ok(ada.delete(f"/api/teams/{team}/people/{await user_id(app, 'lee')}"))
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(CardComment).where(CardComment.text == "Orphan").values(user_id=None)
        )
        session.add(CardComment(card_id=UUID(card), text="Imported", writer="Trello Writer"))

    answer = (await read(client, token_of(await share(ada, board)))).json()
    [shown] = answer["cards"]
    assert shown["people"] == ["Ada", "Team member"]
    assert [row["name"] for row in shown["comments"]] == [
        "Ada",
        "Team member",
        "Former member",
        "Former member",
        "Trello Writer",
    ]


async def test_no_email_address_or_user_id_is_in_the_answer(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada = await join("ada")
    mia = await join("mia")
    team = await make_team(ada)
    await add(app, team, "mia", "member")
    await ok(
        ada.post(
            f"/api/teams/{team}/invites", json={"email": "invitee@example.com", "role": "member"}
        )
    )
    board = await make_board(ada, team)
    card = await add_card(ada, (await lists_of(ada, board))[0])
    await ok(ada.post(f"/api/cards/{card}/people/{await user_id(app, 'ada')}"))
    await ok(ada.post(f"/api/cards/{card}/people/{await user_id(app, 'mia')}"))
    await ok(mia.post(f"/api/cards/{card}/comments", json={"text": "Hello"}))

    answer = await read(client, token_of(await share(ada, board)))
    assert "@" not in answer.text
    for who in ("ada", "mia"):
        assert str(await user_id(app, who)) not in answer.text


async def test_a_token_that_leads_nowhere_gets_one_same_answer(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    old = token_of(await share(ada, board))
    await refused(client.post("/api/shared", json={"token": "test-unknown-token"}), 404, NO_BOARD)
    await ok(ada.delete(f"/api/boards/{board}/share"))
    await refused(client.post("/api/shared", json={"token": old}), 404, NO_BOARD)
    await share(ada, board)
    await refused(client.post("/api/shared", json={"token": old}), 404, NO_BOARD)
    other = await make_board(ada, await make_team(ada, "Other"), "Shut")
    token = token_of(await share(ada, other))
    await archive(ada, "boards", other)
    response = await client.post("/api/shared", json={"token": token})
    assert (response.status_code, response.json()) == (404, {"detail": NO_BOARD})
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "body",
    [
        b"{}",
        b'{"token": "' + b"a" * 201 + b'"}',
        b'{"token": "a\\u0000b"}',
        b'{"token": "a\\ud800b"}',
    ],
    ids=["missing", "too long", "nul", "lone surrogate"],
)
async def test_a_token_of_the_wrong_shape_is_refused(client: AsyncClient, body: bytes) -> None:
    sent = {"Content-Type": "application/json"}
    assert (await client.post("/api/shared", content=body, headers=sent)).status_code == 422
