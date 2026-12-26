"""Boards, lists, labels, the archive, the search and who may use each route."""

import asyncio
from collections.abc import Awaitable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from live_fake import Silent, use
from sqlalchemy import delete, event, func, select, text, update
from test_files import FakeStorage, use_rustfs
from test_teams import (
    Join,
    add,
    codes_of,
    holding,
    make_pro,
    make_team,
    together,
    user_id,
    waiting,
)

from app.boards import boards, cards
from app.config import Settings
from app.main import create_app
from app.models import Board, BoardLabel, BoardList, BoardRule, Card, CardLink, User
from app.platforms.storage import Info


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


async def ok(request: Awaitable[Response]) -> Response:
    response = await request
    assert response.status_code in (200, 201, 204), response.text
    return response


async def refused(request: Awaitable[Response], code: int, detail: str) -> None:
    response = await request
    assert (response.status_code, response.json()) == (code, {"detail": detail})


async def make_board(client: AsyncClient, team: str, title: str = "Plan") -> str:
    body = {"title": title, "colour": "blue"}
    return (await ok(client.post(f"/api/teams/{team}/boards", json=body))).json()["id"]


async def board_of(client: AsyncClient, board: str) -> dict[str, Any]:
    return (await ok(client.get(f"/api/boards/{board}"))).json()


async def lists_of(client: AsyncClient, board: str) -> list[str]:
    return [row["id"] for row in (await board_of(client, board))["lists"]]


async def add_card(client: AsyncClient, list_id: str, title: str = "Card") -> str:
    return (await ok(client.post(f"/api/lists/{list_id}/cards", json={"title": title}))).json()[
        "id"
    ]


async def card_of(client: AsyncClient, card: str) -> dict[str, Any]:
    return (await ok(client.get(f"/api/cards/{card}"))).json()


async def archive(client: AsyncClient, kind: str, id: str, archived: bool = True) -> None:
    await ok(client.post(f"/api/{kind}/{id}", json={"archived": archived}))


async def add_label(client: AsyncClient, board: str, name: str = "Bug") -> str:
    body = {"name": name, "colour": "red"}
    return (await ok(client.post(f"/api/boards/{board}/labels", json=body))).json()["id"]


async def add_link(app: FastAPI, card: str) -> str:
    link = uuid4()
    async with app.state.sessions.begin() as session:
        session.add(
            CardLink(id=link, card_id=UUID(card), name="Spec", url="https://example.com/spec")
        )
    return str(link)


async def upload(app: FastAPI, client: AsyncClient, name: str = "notes.txt") -> str:
    body = {"name": name, "size": 5, "type": "text/plain"}
    started = (await ok(client.post("/api/files", json=body))).json()
    file = started["file"]["id"]
    owner = (await ok(client.get("/api/auth/me"))).json()["id"]
    app.state.storage.objects[f"files/{owner}/{file}"] = Info(5, "text/plain")
    await ok(client.post(f"/api/files/{file}/finish"))
    return file


async def make_template(app: FastAPI, board: str) -> None:
    async with app.state.sessions.begin() as session:
        await session.execute(update(Board).where(Board.id == UUID(board)).values(is_template=True))


async def test_a_new_board_has_three_lists(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    body = {"title": "  Plan  ", "colour": "green"}
    made = (await ok(ada.post(f"/api/teams/{team}/boards", json=body))).json()
    assert made == {"id": made["id"], "title": "Plan", "colour": "green", "archived": False}
    assert (await ok(ada.get(f"/api/teams/{team}/boards"))).json() == [made]
    shown = await board_of(ada, made["id"])
    assert [row["title"] for row in shown["lists"]] == ["To do", "Doing", "Done"]
    assert shown == {
        **made,
        "team_id": team,
        "role": "owner",
        "lists": shown["lists"],
        "template": False,
        "shared": False,
        "labels": [],
        "people": [
            {
                "user_id": str(await user_id(app, "ada")),
                "name": None,
                "email": "ada@example.com",
                "role": "owner",
            }
        ],
        "cards": [],
    }


async def test_a_board_says_if_it_is_a_template_or_shared_and_never_shows_the_share_hash(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    board, model = await make_board(ada, team), await make_board(ada, team, "Model")
    await make_template(app, model)
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(Board).where(Board.id == UUID(board)).values(share_hash="test-share-hash")
        )
    shared = await ok(ada.get(f"/api/boards/{board}"))
    assert (shared.json()["template"], shared.json()["shared"]) == (False, True)
    assert "test-share-hash" not in shared.text
    assert (await board_of(ada, model))["template"] is True


@pytest.mark.parametrize("title", ["", "  ", "a" * 201, "a\nb", "a\x00b"], ids=repr)
async def test_a_title_must_be_readable(join: Join, title: str) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada), "a" * 200)
    response = await ada.post(f"/api/boards/{board}", json={"title": title})
    assert response.status_code == 422


async def test_a_board_is_renamed_recoloured_archived_and_deleted(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    board = await make_board(ada, team)
    url = f"/api/boards/{board}"
    await ok(ada.post(url, json={"title": "Road", "colour": "pink"}))
    await ok(ada.post(url, json={"archived": True}))
    await ok(ada.post(url, json={"archived": True}))
    [summary] = (await ok(ada.get(f"/api/teams/{team}/boards"))).json()
    assert summary == {"id": board, "title": "Road", "colour": "pink", "archived": True}
    # Bringing back one that is not archived is fine too.
    await ok(ada.post(url, json={"archived": False}))
    await ok(ada.post(url, json={"archived": False}))
    assert (await board_of(ada, board))["archived"] is False
    assert (await ada.post(url, json={"colour": "black"})).status_code == 422
    await ok(ada.delete(url))
    assert (await ok(ada.get(f"/api/teams/{team}/boards"))).json() == []


async def test_a_free_team_holds_a_limited_number_of_boards(
    app: FastAPI, settings: Settings, join: Join
) -> None:
    settings.free_team_boards = 2
    ada = await join("ada")
    team = await make_team(ada)
    first = await make_board(ada, team)
    await make_board(ada, team)
    body = {"title": "Third", "colour": "blue"}
    limit = "A free team holds 2 boards. Upgrade to Pro, or archive a board."
    await refused(ada.post(f"/api/teams/{team}/boards", json=body), 409, limit)
    await ok(ada.post(f"/api/boards/{first}", json={"archived": True}))
    third = await make_board(ada, team, "Third")
    await refused(ada.post(f"/api/boards/{first}", json={"archived": False}), 409, limit)
    await ok(ada.post(f"/api/boards/{third}", json={"title": "Still here", "archived": False}))
    await make_pro(app, "ada")
    await ok(ada.post(f"/api/boards/{first}", json={"archived": False}))
    await make_board(ada, team, "Fourth")


async def test_a_template_is_left_out_of_the_list_the_search_and_the_free_limit(
    app: FastAPI, settings: Settings, join: Join
) -> None:
    settings.free_team_boards = 2
    ada = await join("ada")
    team = await make_team(ada)
    plan = await make_board(ada, team, "Plan")
    model = await make_board(ada, team, "Model")
    await make_template(app, model)
    await add_card(ada, (await lists_of(ada, model))[0], "fence in template")
    await add_card(ada, (await lists_of(ada, plan))[0], "fence in plan")
    assert [row["title"] for row in (await ok(ada.get(f"/api/teams/{team}/boards"))).json()] == [
        "Plan"
    ]
    assert await found(ada, team, "fence") == ["fence in plan"]
    # The template does not use a place, so a second board fits.
    await make_board(ada, team, "Second")
    limit = "A free team holds 2 boards. Upgrade to Pro, or archive a board."
    await refused(ada.post(f"/api/teams/{team}/boards", json=BOARD), 409, limit)
    # A template can be archived and brought back even when the team is full.
    await ok(ada.post(f"/api/boards/{model}", json={"archived": True}))
    await ok(ada.post(f"/api/boards/{model}", json={"archived": False}))


async def test_two_boards_made_at_once_for_the_last_place_give_one(
    app: FastAPI, settings: Settings, join: Join
) -> None:
    settings.free_team_boards = 2
    ada = await join("ada")
    team = await make_team(ada)
    await make_board(ada, team)
    body = {"title": "Next", "colour": "blue"}
    url = f"/api/teams/{team}/boards"
    answers = await together(app, "boards", ada.post(url, json=body), ada.post(url, json=body))
    assert codes_of(answers) == [201, 409]


async def test_two_boards_brought_back_at_once_for_the_last_place_give_one(
    app: FastAPI, settings: Settings, join: Join
) -> None:
    settings.free_team_boards = 1
    ada = await join("ada")
    team = await make_team(ada)
    archived = []
    for _ in range(2):
        board = await make_board(ada, team)
        await ok(ada.post(f"/api/boards/{board}", json={"archived": True}))
        archived.append(f"/api/boards/{board}")
    answers = await together(
        app, "boards", *(ada.post(url, json={"archived": False}) for url in archived)
    )
    assert codes_of(answers) == [204, 409]


async def test_lists_are_added_renamed_moved_and_archived(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo, doing, done = await lists_of(ada, board)
    made = (await ok(ada.post(f"/api/boards/{board}/lists", json={"title": "Later"}))).json()
    later = made["id"]
    assert made == {"id": later, "title": "Later"}
    await ok(ada.post(f"/api/lists/{todo}", json={"title": "Next"}))
    await ok(ada.post(f"/api/lists/{later}/move", json={"before": todo}))
    assert await lists_of(ada, board) == [later, todo, doing, done]
    await ok(ada.post(f"/api/lists/{later}/move", json={"before": None}))
    assert await lists_of(ada, board) == [todo, doing, done, later]

    card = await add_card(ada, doing)
    await archive(ada, "lists", doing)
    shown = await board_of(ada, board)
    assert [row["title"] for row in shown["lists"]] == ["Next", "Done", "Later"]
    assert shown["cards"] == []
    bad = "You cannot move it in front of that one."
    await refused(ada.post(f"/api/lists/{done}/move", json={"before": doing}), 422, bad)
    await refused(ada.post(f"/api/lists/{done}/move", json={"before": done}), 422, bad)
    # It keeps its place, and its cards come back with it.
    await archive(ada, "lists", doing, False)
    assert await lists_of(ada, board) == [todo, doing, done, later]
    assert [row["id"] for row in (await board_of(ada, board))["cards"]] == [card]


async def test_a_board_holds_a_limited_number_of_lists_and_labels(
    join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(boards, "LISTS_PER_BOARD", 4)
    monkeypatch.setattr(boards, "LABELS_PER_BOARD", 1)
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    url = f"/api/boards/{board}/lists"
    fourth = (await ok(ada.post(url, json={"title": "Fourth"}))).json()["id"]
    await archive(ada, "lists", fourth)
    await refused(
        ada.post(url, json={"title": "Fifth"}), 409, "A board holds 4 lists, archived ones too."
    )
    await add_label(ada, board)
    body = {"name": "Two", "colour": "red"}
    await refused(
        ada.post(f"/api/boards/{board}/labels", json=body), 409, "A board holds 1 labels."
    )


async def test_labels_are_made_changed_and_deleted(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    label = await add_label(ada, board)
    card = await add_card(ada, (await lists_of(ada, board))[0])
    await ok(ada.post(f"/api/cards/{card}/labels/{label}"))
    await ok(ada.post(f"/api/labels/{label}", json={"name": "Defect"}))
    await ok(ada.post(f"/api/labels/{label}", json={"colour": "grey"}))
    assert (await board_of(ada, board))["labels"] == [
        {"id": label, "name": "Defect", "colour": "grey"}
    ]
    await ok(ada.delete(f"/api/labels/{label}"))
    shown = await board_of(ada, board)
    assert (shown["labels"], shown["cards"][0]["label_ids"]) == ([], [])


async def test_the_archive_shows_lists_and_cards_newest_first_in_pages(
    join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo, doing, _ = await lists_of(ada, board)
    card = await add_card(ada, todo, "Old")
    await archive(ada, "cards", card)
    await archive(ada, "lists", doing)
    url = f"/api/boards/{board}/archive"
    newest, oldest = (await ok(ada.get(url))).json()
    assert newest == {**newest, "kind": "list", "id": doing, "title": "Doing", "list_id": None}
    assert oldest == {**oldest, "kind": "card", "id": card, "title": "Old", "list_id": todo}
    monkeypatch.setattr(boards, "ARCHIVE_PAGE", 1)
    assert (await ok(ada.get(url))).json() == [newest]
    assert (await ok(ada.get(url, params={"offset": 1}))).json() == [oldest]
    assert (await ada.get(url, params={"offset": -1})).status_code == 422


async def found(client: AsyncClient, team: str, q: str) -> list[str]:
    rows = (await ok(client.get(f"/api/teams/{team}/search", params={"q": q}))).json()
    return sorted(row["title"] for row in rows)


async def test_search_finds_cards_by_any_part_of_title_or_description(join: Join) -> None:
    ada, bob = await join("ada"), await join("bob")
    team, other = await make_team(ada), await make_team(bob)
    board = await make_board(ada, team)
    todo = (await lists_of(ada, board))[0]
    card = await add_card(ada, todo, "Paint the Fence")
    await ok(ada.post(f"/api/cards/{card}", json={"description": "Use 50% white_wash \\ now"}))
    await add_card(ada, todo, "Mow 500 lawns")
    theirs = await make_board(bob, other)
    await add_card(bob, (await lists_of(bob, theirs))[0], "Their fence")

    [row] = (await ok(ada.get(f"/api/teams/{team}/search", params={"q": " fENc "}))).json()
    assert row == {
        **row,
        "id": card,
        "board_id": board,
        "board_title": "Plan",
        "list_id": todo,
        "has_description": True,
    }
    # % and _ and a backslash mean themselves.
    for q in ("50%", "white_", "\\ now"):
        assert await found(ada, team, q) == ["Paint the Fence"], q
    for q in ("%", "_"):
        assert await found(ada, team, q) == ["Paint the Fence"], q
    for q in ("p%e", "' OR 1=1 --", "a & !b", "   ", ""):
        assert await found(ada, team, q) == [], q
    for q in ("a\x00", "a" * 201):
        assert (await ada.get(f"/api/teams/{team}/search", params={"q": q})).status_code == 422


async def test_search_leaves_out_the_archived_and_stops_at_the_limit(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    board, gone = await make_board(ada, team), await make_board(ada, team)
    todo, doing, done = await lists_of(ada, board)
    await add_card(ada, todo, "fence one")
    second = await add_card(ada, todo, "fence two")
    await archive(ada, "cards", await add_card(ada, todo, "fence archived"))
    await add_card(ada, doing, "fence in an archived list")
    await archive(ada, "lists", doing)
    await add_card(ada, (await lists_of(ada, gone))[0], "fence on an archived board")
    await ok(ada.post(f"/api/boards/{gone}", json={"archived": True}))
    assert await found(ada, team, "fence") == ["fence one", "fence two"]

    # The last changed come first.
    async with app.state.sessions.begin() as session:
        later = datetime.now(UTC) + timedelta(days=1)
        await session.execute(update(Card).where(Card.id == UUID(second)).values(updated_at=later))
    monkeypatch.setattr(boards, "FOUND_AT_MOST", 1)
    assert await found(ada, team, "fence") == ["fence two"]


async def test_reading_a_board_takes_the_same_queries_for_one_card_and_thirty(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo = (await lists_of(ada, board))[0]
    label = await add_label(ada, board)
    statements: list[str] = []
    engine = app.state.sessions.kw["bind"].sync_engine

    def seen(connection: object, cursor: object, statement: str, *rest: object) -> None:
        statements.append(statement)

    async def fill(count: int) -> None:
        for _ in range(count):
            card = await add_card(ada, todo)
            await ok(ada.post(f"/api/cards/{card}/labels/{label}"))

    async def queries() -> int:
        statements.clear()
        event.listen(engine, "before_cursor_execute", seen)
        try:
            await board_of(ada, board)
        finally:
            event.remove(engine, "before_cursor_execute", seen)
        return len(statements)

    await fill(1)
    one = await queries()
    await fill(29)
    assert await queries() == one


RANK = {"viewer": 0, "member": 1, "owner": 2}
TITLE = {"title": "New"}
BOARD = {"title": "New", "colour": "red"}
# Method, path, body, the lowest role that may, and the answer to it.
ROUTES: list[tuple[str, str, Mapping[str, object] | None, str, int]] = [
    ("GET", "/api/teams/{team}/boards", None, "viewer", 200),
    ("POST", "/api/teams/{team}/boards", BOARD, "member", 201),
    ("GET", "/api/teams/{team}/search?q=a", None, "viewer", 200),
    ("GET", "/api/boards/{board}", None, "viewer", 200),
    ("POST", "/api/boards/{board}", TITLE, "member", 204),
    ("POST", "/api/boards/{board}", {"archived": False}, "member", 204),
    ("DELETE", "/api/boards/{board}", None, "owner", 204),
    ("GET", "/api/boards/{board}/archive", None, "viewer", 200),
    ("POST", "/api/boards/{board}/lists", TITLE, "member", 201),
    ("POST", "/api/lists/{list}", TITLE, "member", 204),
    ("POST", "/api/lists/{list}/move", {"before": None}, "member", 204),
    ("POST", "/api/lists/{list}/cards", TITLE, "member", 201),
    ("POST", "/api/boards/{board}/labels", {"name": "A", "colour": "red"}, "member", 201),
    ("POST", "/api/labels/{label}", {"name": "B"}, "member", 204),
    ("DELETE", "/api/labels/{label}", None, "member", 204),
    ("GET", "/api/cards/{card}", None, "viewer", 200),
    ("POST", "/api/cards/{card}", TITLE, "member", 204),
    ("POST", "/api/cards/{card}/move", {"list_id": "{list}", "before": None}, "member", 204),
    ("DELETE", "/api/cards/{archived}", None, "member", 204),
    ("POST", "/api/cards/{card}/labels/{label}", None, "member", 204),
    ("DELETE", "/api/cards/{card}/labels/{label}", None, "member", 204),
    ("POST", "/api/cards/{card}/people/{person}", None, "member", 204),
    ("DELETE", "/api/cards/{card}/people/{person}", None, "member", 204),
    ("POST", "/api/cards/{card}/checklists", TITLE, "member", 201),
    ("POST", "/api/checklists/{checklist}", TITLE, "member", 204),
    ("DELETE", "/api/checklists/{checklist}", None, "member", 204),
    ("POST", "/api/checklists/{checklist}/items", {"text": "Do"}, "member", 201),
    ("POST", "/api/items/{item}", {"done": True}, "member", 204),
    ("DELETE", "/api/items/{item}", None, "member", 204),
    ("POST", "/api/cards/{card}/comments", {"text": "Hi"}, "member", 201),
    ("POST", "/api/comments/{comment}", {"text": "Hi"}, "member", 204),
    ("DELETE", "/api/comments/{comment}", None, "member", 204),
    ("POST", "/api/cards/{card}/files", {"file_id": "{spare}"}, "member", 204),
    ("GET", "/api/cards/{card}/files/{file}/download", None, "viewer", 200),
    ("DELETE", "/api/cards/{card}/files/{file}", None, "member", 204),
    ("DELETE", "/api/links/{link}", None, "member", 204),
]
NAMES = {"lists": "list", "boards": "board", "labels": "label", "cards": "card"} | {
    "teams": "team",
    "links": "link",
    "checklists": "checklist",
    "items": "item",
    "comments": "comment",
}


@pytest.mark.parametrize("route", ROUTES, ids=[f"{m} {p} {b}" for m, p, b, *_ in ROUTES])
async def test_every_role_on_every_route(
    app: FastAPI, join: Join, route: tuple[str, str, Mapping[str, object] | None, str, int]
) -> None:
    method, path, body, lowest, done = route
    owner = await join("owner")
    team = await make_team(owner)
    clients = {"owner": owner}
    for name in ("member", "viewer", "outsider"):
        clients[name] = await join(name)
    for name in ("member", "viewer"):
        await add(app, team, name, name)
    member = clients["member"]
    board = await make_board(owner, team)
    todo = (await lists_of(owner, board))[0]
    card, archived = await add_card(owner, todo), await add_card(owner, todo)
    await archive(owner, "cards", archived)
    checklist = (await ok(owner.post(f"/api/cards/{card}/checklists", json=TITLE))).json()["id"]
    item = (await ok(owner.post(f"/api/checklists/{checklist}/items", json={"text": "Do"}))).json()
    comment = (await ok(member.post(f"/api/cards/{card}/comments", json={"text": "Hi"}))).json()
    file, spare = await upload(app, member), await upload(app, member)
    await ok(member.post(f"/api/cards/{card}/files", json={"file_id": file}))
    ids = {
        "team": team,
        "board": board,
        "list": todo,
        "card": card,
        "archived": archived,
        "label": await add_label(owner, board),
        "person": str(await user_id(app, "viewer")),
        "checklist": checklist,
        "item": item["id"],
        "comment": comment["id"],
        "file": file,
        "spare": spare,
        "link": await add_link(app, card),
    }
    url = path.format(**ids)
    sent = body and {
        key: value.format(**ids) if isinstance(value, str) else value for key, value in body.items()
    }

    thing = NAMES[path.split("/")[2]]
    missing = (404, {"detail": f"That {thing} does not exist."})
    response = await clients["outsider"].request(method, url, json=sent)
    assert (response.status_code, response.json()) == missing
    first = path.split("{")[1].split("}")[0]
    unknown = path.format(**{**ids, first: uuid4()})
    response = await owner.request(method, unknown, json=sent)
    assert (response.status_code, response.json()) == missing
    for who in ("viewer", "member", "owner"):
        if RANK[who] >= RANK[lowest]:
            assert (await clients[who].request(method, url, json=sent)).status_code == done
            break
        response = await clients[who].request(method, url, json=sent)
        assert response.status_code == 403


async def test_signed_out_visitors_are_refused(client: AsyncClient) -> None:
    ids = dict.fromkeys(
        ("team", "board", "list", "card", "archived", "label", "person", "checklist"), uuid4()
    ) | dict.fromkeys(("item", "comment", "file", "spare", "link"), uuid4())
    for method, path, body, *_ in ROUTES:
        sent = body and {
            key: value.format(**ids) if isinstance(value, str) else value
            for key, value in body.items()
        }
        response = await client.request(method, path.format(**ids), json=sent)
        assert response.status_code == 401, path


@pytest.mark.parametrize(
    ("change", "answer"),
    [
        ("DELETE FROM team_members WHERE user_id = :who", 404),
        ("UPDATE team_members SET role = 'viewer' WHERE user_id = :who", 403),
    ],
    ids=["removed", "made a viewer"],
)
async def test_a_person_changed_while_their_request_waits_is_refused(
    app: FastAPI, join: Join, change: str, answer: int
) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    async with holding(app, "SELECT id FROM boards FOR UPDATE") as session:
        request = asyncio.ensure_future(ada.post(f"/api/boards/{board}", json=TITLE))
        await waiting(app, [request])
        await session.execute(text(change), {"who": await user_id(app, "ada")})
    assert (await request).status_code == answer


async def test_boards_are_off_until_they_are_turned_on(settings: Settings) -> None:
    for enabled, files in ((False, True), (True, False), (True, True)):
        settings.boards_enabled = enabled
        settings.storage_provider = "rustfs" if files else None
        app = create_app(settings)
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
        ):
            board = await client.get(f"/api/boards/{uuid4()}")
            assert board.status_code == (401 if enabled else 404)
            attach = await client.post(f"/api/cards/{uuid4()}/files", json={"file_id": "x"})
            assert attach.status_code == (401 if enabled and files else 404)


async def test_a_board_holds_a_limited_number_of_cards(
    join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cards, "CARDS_PER_BOARD", 1)
    ada = await join("ada")
    team = await make_team(ada)
    board, other = await make_board(ada, team), await make_board(ada, team)
    todo, there = (await lists_of(ada, board))[0], (await lists_of(ada, other))[0]
    card = await add_card(ada, todo)
    await add_card(ada, there)
    full = "A board holds 1 cards. Delete some first."
    await refused(ada.post(f"/api/lists/{todo}/cards", json=TITLE), 409, full)
    await refused(
        ada.post(f"/api/cards/{card}/move", json={"list_id": there, "before": None}), 409, full
    )


async def test_leaving_a_team_takes_the_rules_that_assign_that_person(
    app: FastAPI, join: Join
) -> None:
    ada, bob = await join("ada"), await join("bob")
    await join("cyd")
    team, other = await make_team(ada), await make_team(ada, "Other")
    await add(app, team, "bob", "member")
    await add(app, team, "cyd", "member")
    await add(app, other, "bob", "member")
    board, elsewhere = await make_board(ada, team), await make_board(ada, other)
    todo, there = (await lists_of(ada, board))[0], (await lists_of(ada, elsewhere))[0]
    bob_id, cyd_id = await user_id(app, "bob"), await user_id(app, "cyd")
    async with app.state.sessions.begin() as session:
        session.add_all(
            [
                BoardRule(
                    board_id=UUID(board),
                    trigger="created",
                    list_id=UUID(todo),
                    action="assign",
                    user_id=bob_id,
                ),
                BoardRule(
                    board_id=UUID(board),
                    trigger="created",
                    list_id=UUID(todo),
                    action="assign",
                    user_id=cyd_id,
                ),
                BoardRule(
                    board_id=UUID(board), trigger="created", list_id=UUID(todo), action="tick"
                ),
                BoardRule(
                    board_id=UUID(elsewhere),
                    trigger="created",
                    list_id=UUID(there),
                    action="assign",
                    user_id=bob_id,
                ),
            ]
        )
    platform = use(app, Silent())

    await ok(bob.delete(f"/api/teams/{team}/people/{bob_id}"))

    async with app.state.sessions() as session:
        rows = await session.execute(
            select(BoardRule.board_id, BoardRule.action, BoardRule.user_id)
        )
    kept = {(str(row.board_id), row.action, row.user_id and str(row.user_id)) for row in rows}
    assert kept == {
        (board, "assign", str(cyd_id)),
        (board, "tick", None),
        (elsewhere, "assign", str(bob_id)),
    }
    # The board that lost only a rule is still told.
    assert {data["id"] for _, _, data in platform.sent if data["kind"] == "board"} == {board}


@pytest.mark.parametrize(
    ("gone", "left"),
    [
        ("board", 0),
        ("list", 0),
        ("to_list", 0),
        ("label", 0),
        ("with_label", 0),
        ("person", 0),
        ("other", 1),
    ],
)
async def test_a_rule_goes_with_anything_it_names(
    app: FastAPI, join: Join, gone: str, left: int
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    await join("bob")
    await add(app, team, "bob", "member")
    board = await make_board(ada, team)
    todo, doing = (await lists_of(ada, board))[:2]
    bug, urgent = await add_label(ada, board, "Bug"), await add_label(ada, board, "Urgent")
    spare = await add_label(ada, board, "Spare")
    targets: dict[str, tuple[type[Board | BoardList | BoardLabel | User], str]] = {
        "board": (Board, board),
        "list": (BoardList, todo),
        "to_list": (BoardList, doing),
        "label": (BoardLabel, bug),
        "with_label": (BoardLabel, urgent),
        "person": (User, str(await user_id(app, "bob"))),
        "other": (BoardLabel, spare),
    }
    async with app.state.sessions.begin() as session:
        session.add(
            BoardRule(
                board_id=UUID(board),
                trigger="labelled",
                list_id=UUID(todo),
                label_id=UUID(bug),
                action="move",
                to_list_id=UUID(doing),
                with_label_id=UUID(urgent),
                user_id=UUID(targets["person"][1]),
                days=3,
            )
        )
    model, id = targets[gone]
    async with app.state.sessions.begin() as session:
        await session.execute(delete(model).where(model.id == UUID(id)))
    async with app.state.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(BoardRule)) == left
