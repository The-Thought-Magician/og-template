"""Presence: who is on which cell or card, passed on to the team's members and never stored."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from live_fake import Silent, use
from sqlalchemy import select, update
from test_boards import board_of, make_board
from test_live_updates import pusher_settings
from test_tables_books import first_table, make_book, ok
from test_teams import Join, add, make_team, user_id

from app.config import Settings
from app.live import Live
from app.main import create_app
from app.models import TableColumn, TableRow, User
from app.platforms import PlatformError
from app.rate import Window

KEYS = {"kind", "id", "name", "place", "box", "row", "column", "card", "editing", "time"}


@pytest.fixture
def settings(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    pusher_settings(monkeypatch)
    settings.tables_enabled = True
    settings.boards_enabled = True
    settings.realtime_provider = "pusher"
    return settings


async def row_of(app: FastAPI, table: str) -> str:
    async with app.state.sessions() as session:
        found = await session.scalar(select(TableRow.id).where(TableRow.table_id == table).limit(1))
    assert found is not None
    return str(found)


async def column_of(app: FastAPI, table: str) -> str:
    async with app.state.sessions() as session:
        found = await session.scalar(
            select(TableColumn.id).where(TableColumn.table_id == table).limit(1)
        )
    assert found is not None
    return str(found)


async def new_card(client: AsyncClient, board: str) -> str:
    lists = (await board_of(client, board))["lists"]
    response = await ok(client.post(f"/api/lists/{lists[0]['id']}/cards", json={"title": "Card"}))
    return str(response.json()["id"])


async def setup(join: Join, app: FastAPI) -> tuple[AsyncClient, str, str, str]:
    """Ada owns a team with a book and a board. Returns her client and the team, book and board."""
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    board = await make_board(ada, team)
    return ada, team, book, board


async def rename(app: FastAPI, person: UUID, name: str) -> None:
    async with app.state.sessions.begin() as session:
        await session.execute(update(User).where(User.id == person).values(name=name))


async def say(client: AsyncClient, place: dict[str, Any]) -> Response:
    return await client.post("/api/presence", json=place)


async def book_place(app: FastAPI, book: str) -> dict[str, Any]:
    table = await first_table(app, book)
    return {
        "kind": "book",
        "id": book,
        "row": await row_of(app, table),
        "column": await column_of(app, table),
    }


async def test_the_route_is_off_until_realtime_is_chosen(settings: Settings) -> None:
    off = create_app(settings.model_copy(update={"realtime_provider": None}))
    async with AsyncClient(transport=ASGITransport(off), base_url="http://test") as client:
        assert (await say(client, {"kind": "book", "id": str(uuid4())})).status_code == 404
    assert off.state.live.platform is None
    await off.state.live.present([uuid4()], {"kind": "presence"})


@pytest.mark.parametrize("who", ["owner", "member", "viewer", "outsider", "unknown"])
@pytest.mark.parametrize("kind", ["book", "board"])
async def test_every_role_may_say_where_it_is_and_others_get_404(
    join: Join, app: FastAPI, who: str, kind: str
) -> None:
    ada, team, book, board = await setup(join, app)
    use(app, Silent())
    client = ada
    if who in ("member", "viewer", "outsider"):
        client = await join(who)
    if who in ("member", "viewer"):
        await add(app, team, who, who)
    if who == "unknown":
        body: dict[str, Any] = {"kind": kind, "id": str(uuid4())}
    elif kind == "book":
        body = await book_place(app, book)
    else:
        body = {"kind": "board", "id": board, "card": await new_card(ada, board)}
    expected = 404 if who in ("outsider", "unknown") else 204
    assert (await say(client, body)).status_code == expected


async def test_a_row_or_column_of_another_book_is_not_found(join: Join, app: FastAPI) -> None:
    ada, team, book, _ = await setup(join, app)
    app.state.presence_limit = Window(10, 3600.0)
    other = await make_book(ada, team, "Other")
    place = await book_place(app, book)
    other_place = await book_place(app, other)
    row = await say(ada, {**place, "row": other_place["row"]})
    assert (row.status_code, row.json()["detail"]) == (404, "That row does not exist.")
    column = await say(ada, {**place, "column": other_place["column"]})
    assert (column.status_code, column.json()["detail"]) == (404, "That column does not exist.")


async def test_a_card_of_another_board_is_not_found(join: Join, app: FastAPI) -> None:
    ada, team, _, board = await setup(join, app)
    other = await make_board(ada, team, "Other")
    card = await new_card(ada, other)
    response = await say(ada, {"kind": "board", "id": board, "card": card})
    assert (response.status_code, response.json()["detail"]) == (404, "That card does not exist.")


@pytest.mark.parametrize(
    "shape",
    [
        {"kind": "book", "card": str(uuid4())},
        {"kind": "board", "row": str(uuid4())},
        {"kind": "board", "column": str(uuid4())},
        {"kind": "board", "editing": True},
        {"kind": "book", "column": str(uuid4())},
        {"kind": "book", "row": str(uuid4()), "editing": True},
        {"kind": "book", "editing": True},
    ],
    ids=[
        "card in a book",
        "row on a board",
        "column on a board",
        "editing a board",
        "column without row",
        "editing without column",
        "editing without row",
    ],
)
async def test_a_place_that_does_not_fit_its_kind_is_refused(
    join: Join, app: FastAPI, shape: dict[str, Any]
) -> None:
    ada, _, book, board = await setup(join, app)
    place = {"id": book if shape["kind"] == "book" else board, **shape}
    assert (await say(ada, place)).status_code == 422


async def test_the_team_gets_the_place_with_ids_only_and_nothing_else(
    join: Join, app: FastAPI
) -> None:
    ada, team, book, _ = await setup(join, app)
    await join("bob")
    await add(app, team, "bob", "member")
    await join("carol")
    await add(app, team, "carol", "viewer")
    await join("dan")  # An outsider, who must get none of it.
    await rename(app, await user_id(app, "ada"), "Ada")
    platform = use(app, Silent())
    place = {**await book_place(app, book), "editing": True}
    assert (await say(ada, place)).status_code == 204
    members = {await user_id(app, name) for name in ("ada", "bob", "carol")}
    assert {channel for channel, _, _ in platform.sent} == {
        f"private-user-{member}" for member in members
    }
    assert len(platform.sent) == 3
    for _, event, data in platform.sent:
        assert event == "changed"
        assert set(data) == KEYS
        assert (data["kind"], data["id"], data["name"]) == (
            "presence",
            str(await user_id(app, "ada")),
            "Ada",
        )
        assert (data["place"], data["box"], data["row"], data["column"]) == (
            "book",
            book,
            place["row"],
            place["column"],
        )
        assert (data["card"], data["editing"]) == ("", "1")
        datetime.fromisoformat(data["time"])


async def test_a_board_place_names_its_card_and_no_row(join: Join, app: FastAPI) -> None:
    ada, _, _, board = await setup(join, app)
    # The card is made first: making it sends its own live update, which is not the place.
    card = await new_card(ada, board)
    platform = use(app, Silent())
    assert (await say(ada, {"kind": "board", "id": board, "card": card})).status_code == 204
    ((_, _, data),) = platform.sent
    assert (
        data["place"],
        data["box"],
        data["card"],
        data["row"],
        data["column"],
        data["editing"],
    ) == (
        "board",
        board,
        card,
        "",
        "",
        "0",
    )


@pytest.mark.parametrize("name, shown", [(None, "Someone"), ("Ada", "Ada")])
async def test_a_person_without_a_name_is_shown_as_someone(
    join: Join, app: FastAPI, name: str | None, shown: str
) -> None:
    ada, _, book, _ = await setup(join, app)
    if name is not None:
        await rename(app, await user_id(app, "ada"), name)
    platform = use(app, Silent())
    assert (await say(ada, {"kind": "book", "id": book})).status_code == 204
    assert [data["name"] for _, _, data in platform.sent] == [shown]


async def test_a_message_reads_the_team_once_and_passes_it_on_once(
    join: Join, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada, team, book, _ = await setup(join, app)
    await join("bob")
    await add(app, team, "bob", "member")
    use(app, Silent())
    passed: list[list[UUID]] = []
    original = Live.present

    async def spy(self: Live, user_ids: list[UUID], data: dict[str, str]) -> None:
        passed.append(user_ids)
        await original(self, user_ids, data)

    monkeypatch.setattr(Live, "present", spy)
    assert (await say(ada, {"kind": "book", "id": book})).status_code == 204
    assert len(passed) == 1 and len(passed[0]) == 2


async def test_a_second_message_within_the_limit_is_dropped_without_an_error(
    join: Join, app: FastAPI
) -> None:
    ada, _, book, _ = await setup(join, app)
    platform = use(app, Silent())
    app.state.presence_limit = Window(1, 3600.0)
    place = {"kind": "book", "id": book}
    assert (await say(ada, place)).status_code == 204
    sent = len(platform.sent)
    assert sent > 0
    dropped = await say(ada, {"kind": "book", "id": str(uuid4())})
    assert dropped.status_code == 204
    assert len(platform.sent) == sent


@pytest.mark.parametrize("fault", [PlatformError("Fake", 500), RuntimeError("boom")])
async def test_a_failed_send_does_not_fail_the_presence(
    join: Join, app: FastAPI, fault: Exception
) -> None:
    ada, _, book, _ = await setup(join, app)
    platform = use(app, Silent())
    platform.error = fault
    assert (await say(ada, {"kind": "book", "id": book})).status_code == 204


async def test_a_send_that_hangs_is_given_up_without_failing_the_presence(
    join: Join, app: FastAPI
) -> None:
    ada, _, book, _ = await setup(join, app)
    platform = use(app, Silent())
    platform.hang = True
    assert (await say(ada, {"kind": "book", "id": book})).status_code == 204
