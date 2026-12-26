"""Cards: what they hold, where they move, and what is refused from another board or team."""

import asyncio
from collections.abc import Awaitable
from uuid import UUID, uuid4

import pytest
from conftest import Join
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select, text
from test_boards import (
    add_card,
    add_label,
    archive,
    board_of,
    card_of,
    lists_of,
    make_board,
    ok,
    refused,
    settings,  # noqa: F401  (a fixture)
    storage,  # noqa: F401  (a fixture)
    upload,
)
from test_teams import add, codes_of, holding, make_team, together, user_id, waiting

from app.models import Card

NO_LIST = "That list does not exist."
NO_LABEL = "That label does not exist."
NO_PERSON = "That person is not in the team."
BAD_BEFORE = "You cannot move it in front of that one."


def move(
    client: AsyncClient, card: str, list_id: str, before: str | None = None
) -> Awaitable[Response]:
    return client.post(f"/api/cards/{card}/move", json={"list_id": list_id, "before": before})


async def order(client: AsyncClient, board: str, list_id: str) -> list[str]:
    cards = (await board_of(client, board))["cards"]
    return [card["id"] for card in cards if card["list_id"] == list_id]


async def positions(app: FastAPI) -> dict[UUID, list[int]]:
    """Each list's positions, archived cards too."""
    async with app.state.sessions() as session:
        rows = await session.execute(
            select(Card.list_id, Card.position).order_by(Card.list_id, Card.position)
        )
        found: dict[UUID, list[int]] = {}
        for list_id, position in rows:
            found.setdefault(list_id, []).append(position)
    return found


def check_numbered(found: dict[UUID, list[int]], total: int) -> None:
    assert sum(len(rows) for rows in found.values()) == total
    for rows in found.values():
        assert rows == list(range(1, len(rows) + 1))


async def test_a_new_card_goes_to_the_end_with_nothing_on_it(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo = (await lists_of(ada, board))[0]
    response = await ok(ada.post(f"/api/lists/{todo}/cards", json={"title": " Paint "}))
    assert response.status_code == 201
    made = response.json()
    assert made == {
        "id": made["id"],
        "list_id": todo,
        "title": "Paint",
        "due_at": None,
        "due_done": False,
        "label_ids": [],
        "people_ids": [],
        "checklist": {"done": 0, "total": 0},
        "comment_count": 0,
        "file_count": 0,
        "has_description": False,
    }
    second = await add_card(ada, todo)
    assert await order(ada, board, todo) == [made["id"], second]
    await archive(ada, "lists", todo)
    await refused(
        ada.post(f"/api/lists/{todo}/cards", json={"title": "More"}), 409, "That list is archived."
    )


async def test_a_card_holds_what_is_on_it(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "viewer")
    board = await make_board(ada, team)
    todo = (await lists_of(ada, board))[0]
    card = await add_card(ada, todo)
    url = f"/api/cards/{card}"
    label = await add_label(ada, board)
    bob, me = str(await user_id(app, "bob")), str(await user_id(app, "ada"))
    for _ in range(2):
        await ok(ada.post(f"{url}/labels/{label}"))
        await ok(ada.post(f"{url}/people/{bob}"))
    steps = (await ok(ada.post(f"{url}/checklists", json={"title": "Steps"}))).json()
    items = f"/api/checklists/{steps['id']}/items"
    first = (await ok(ada.post(items, json={"text": "Buy"}))).json()
    await ok(ada.post(items, json={"text": "Brush"}))
    await ok(ada.post(f"/api/items/{first['id']}", json={"done": True}))
    said = (await ok(ada.post(f"{url}/comments", json={"text": "  On it\nsoon  "}))).json()
    file = await upload(app, ada)
    for _ in range(2):
        await ok(ada.post(f"{url}/files", json={"file_id": file}))

    [summary] = (await board_of(ada, board))["cards"]
    shown = await card_of(ada, card)
    assert summary == {
        **summary,
        "label_ids": [label],
        "people_ids": [bob],
        "checklist": {"done": 1, "total": 2},
        "comment_count": 1,
        "file_count": 1,
    }
    assert shown == {**shown, **summary, "board_id": board, "description": "", "archived": False}
    assert [(row["title"], [i["text"] for i in row["items"]]) for row in shown["checklists"]] == [
        ("Steps", ["Buy", "Brush"])
    ]
    assert shown["comments"] == [said]
    assert said == {**said, "user_id": me, "name": None, "text": "On it\nsoon"}
    assert shown["files"] == [{"id": file, "name": "notes.txt", "size": 5, "type": "text/plain"}]
    # Newest first, and a repeat adds no line.
    assert [(line["kind"], line["name"], line["person_id"]) for line in shown["activity"]] == [
        ("file_added", "notes.txt", None),
        ("comment_added", None, None),
        ("checklist_added", "Steps", None),
        ("person_added", None, bob),
        ("label_added", "Bug", None),
        ("card_created", "To do", None),
    ]

    for _ in range(2):
        await ok(ada.delete(f"{url}/labels/{label}"))
        await ok(ada.delete(f"{url}/people/{bob}"))
    shown = await card_of(ada, card)
    assert (shown["label_ids"], shown["people_ids"]) == ([], [])
    assert [line["kind"] for line in shown["activity"]][:3] == [
        "person_removed",
        "label_removed",
        "file_added",
    ]


async def test_a_card_is_changed_and_a_missing_field_changes_nothing(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    card = await add_card(ada, (await lists_of(ada, board))[0])
    url = f"/api/cards/{card}"
    due = "2027-03-01T09:30:00Z"
    body = {"title": "Paint", "description": "White\tpaint", "due_at": due, "due_done": True}
    for _ in range(2):
        await ok(ada.post(url, json=body))
    await ok(ada.post(url, json={}))
    await ok(ada.post(url, json={"title": None, "description": None, "due_done": None}))
    shown = await card_of(ada, card)
    assert shown == {**shown, **body, "has_description": True}
    assert [line["kind"] for line in shown["activity"]] == [
        "due_done",
        "due_changed",
        "description_changed",
        "card_renamed",
        "card_created",
    ]
    await ok(ada.post(url, json={"due_at": None, "due_done": False, "description": ""}))
    shown = await card_of(ada, card)
    assert (shown["due_at"], shown["due_done"], shown["has_description"]) == (None, False, False)
    assert shown["activity"][0]["kind"] == "due_not_done"
    await archive(ada, "cards", card)
    await archive(ada, "cards", card)
    assert (await card_of(ada, card))["archived"] is True
    assert (await board_of(ada, board))["cards"] == []
    await archive(ada, "cards", card, False)
    kinds = [line["kind"] for line in (await card_of(ada, card))["activity"]]
    assert kinds[:3] == ["card_restored", "card_archived", "due_not_done"]


@pytest.mark.parametrize(
    "body",
    [
        {"title": ""},
        {"title": "a" * 201},
        {"description": "a" * 20_001},
        {"description": "a\x00"},
        {"due_at": "2027-03-01T09:30:00"},
        {"due_at": "0001-01-01T00:00:00+14:00"},
        {"due_at": "9999-12-31T23:59:59-14:00"},
    ],
    ids=repr,
)
async def test_what_a_card_does_not_take(join: Join, body: dict[str, str]) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    card = await add_card(ada, (await lists_of(ada, board))[0])
    assert (await ada.post(f"/api/cards/{card}", json=body)).status_code == 422


async def test_cards_move_within_and_between_lists(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo, doing, _ = await lists_of(ada, board)
    one, two, three = [await add_card(ada, todo) for _ in range(3)]
    await ok(move(ada, three, todo, one))
    assert await order(ada, board, todo) == [three, one, two]
    await ok(move(ada, three, todo))
    assert await order(ada, board, todo) == [one, two, three]
    await ok(move(ada, two, doing))
    await ok(move(ada, one, doing, two))
    assert await order(ada, board, todo) == [three]
    assert await order(ada, board, doing) == [one, two]
    check_numbered(await positions(app), 3)
    lines = (await card_of(ada, one))["activity"]
    assert [(line["kind"], line["name"]) for line in lines] == [
        ("card_moved", "Doing"),
        ("card_created", "To do"),
    ]
    # Within a list nothing is worth a line.
    assert len((await card_of(ada, three))["activity"]) == 1


async def test_only_an_archived_card_is_deleted_and_the_rest_close_up(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo = (await lists_of(ada, board))[0]
    one, two = await add_card(ada, todo), await add_card(ada, todo)
    await refused(ada.delete(f"/api/cards/{one}"), 409, "Archive the card before you delete it.")
    await archive(ada, "cards", one)
    await ok(ada.delete(f"/api/cards/{one}"))
    assert (await ada.get(f"/api/cards/{one}")).status_code == 404
    assert await order(ada, board, todo) == [two]
    check_numbered(await positions(app), 1)


async def test_a_card_moves_to_another_board_of_the_team_and_loses_its_labels(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    board, other = await make_board(ada, team), await make_board(ada, team)
    todo, there = (await lists_of(ada, board))[0], (await lists_of(ada, other))[1]
    card, stays, waits = (
        await add_card(ada, todo),
        await add_card(ada, todo),
        await add_card(ada, there),
    )
    me = await user_id(app, "ada")
    await ok(ada.post(f"/api/cards/{card}/labels/{await add_label(ada, board)}"))
    await ok(ada.post(f"/api/cards/{card}/people/{me}"))
    await ok(move(ada, card, there, waits))
    shown = await card_of(ada, card)
    assert (shown["board_id"], shown["label_ids"], shown["people_ids"]) == (other, [], [str(me)])
    # The history goes with the card.
    assert [line["kind"] for line in shown["activity"]] == [
        "card_moved",
        "person_added",
        "label_added",
        "card_created",
    ]
    assert await order(ada, other, there) == [card, waits]
    assert await order(ada, board, todo) == [stays]
    check_numbered(await positions(app), 3)


async def test_every_id_from_another_board_or_team_is_refused(app: FastAPI, join: Join) -> None:
    ada, bob = await join("ada"), await join("bob")
    await join("cyd")
    team = await make_team(ada)
    board, other = await make_board(ada, team), await make_board(ada, team)
    # Ada is in this team too, so only the team of the thing can refuse it.
    foreign_team = await make_team(bob)
    await add(app, foreign_team, "ada", "owner")
    foreign = await make_board(bob, foreign_team)
    todo, doing, done = await lists_of(ada, board)
    card, beside = await add_card(ada, todo), await add_card(ada, doing)
    archived = await add_card(ada, doing)
    await archive(ada, "cards", archived)
    there = (await lists_of(ada, other))[0]
    elsewhere = (await lists_of(ada, foreign))[0]
    foreign_card = await add_card(bob, elsewhere)

    for list_id in (elsewhere, str(uuid4())):
        await refused(move(ada, card, list_id), 422, NO_LIST)
    for before in (beside, foreign_card, str(uuid4()), card):
        await refused(move(ada, card, todo, before), 422, BAD_BEFORE)
    await refused(move(ada, card, doing, archived), 422, BAD_BEFORE)
    for before in ((await lists_of(ada, other))[0], elsewhere, str(uuid4())):
        response = ada.post(f"/api/lists/{done}/move", json={"before": before})
        await refused(response, 422, BAD_BEFORE)
    for label in (await add_label(ada, other), await add_label(bob, foreign), str(uuid4())):
        url = f"/api/cards/{card}/labels/{label}"
        await refused(ada.post(url), 422, NO_LABEL)
        await refused(ada.delete(url), 422, NO_LABEL)
    for person in (await user_id(app, "cyd"), uuid4()):
        url = f"/api/cards/{card}/people/{person}"
        await refused(ada.post(url), 422, NO_PERSON)
        await refused(ada.delete(url), 422, NO_PERSON)
    await archive(ada, "lists", done)
    await refused(move(ada, card, done), 422, NO_LIST)
    assert await order(ada, board, todo) == [card]
    assert (await board_of(ada, other))["cards"] == []
    assert there


async def test_twenty_moves_at_once_leave_no_gap_or_repeat(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo, doing, _ = await lists_of(ada, board)
    made = [await add_card(ada, todo) for _ in range(10)]
    answers = await asyncio.gather(
        *(move(ada, card, doing) for card in made),
        *(move(ada, card, todo, None) for card in made),
    )
    assert codes_of(answers) == [204] * 20
    check_numbered(await positions(app), 10)


async def test_two_moves_at_once_leave_no_gap_or_repeat(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo, doing, _ = await lists_of(ada, board)
    one, two = await add_card(ada, todo), await add_card(ada, todo)
    answers = await together(app, "cards", move(ada, one, doing), move(ada, two, doing))
    assert codes_of(answers) == [204, 204]
    check_numbered(await positions(app), 2)


async def test_a_move_to_another_board_holds_that_board_too(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    one, two, other = [await make_board(ada, team) for _ in range(3)]
    there = (await lists_of(ada, other))[0]
    first = await add_card(ada, (await lists_of(ada, one))[0])
    second = await add_card(ada, (await lists_of(ada, two))[0])
    # Their own boards differ, so only the lock on the target makes one wait for the other.
    answers = await together(app, "cards", move(ada, first, there), move(ada, second, there))
    assert codes_of(answers) == [204, 204]
    check_numbered(await positions(app), 2)


async def test_a_card_moved_away_while_a_change_waits_is_not_changed(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    board, other = await make_board(ada, team), await make_board(ada, team)
    there = (await lists_of(ada, other))[0]
    card = await add_card(ada, (await lists_of(ada, board))[0])
    async with holding(app, "SELECT id FROM boards FOR UPDATE") as session:
        request = asyncio.ensure_future(ada.post(f"/api/cards/{card}", json={"title": "Late"}))
        await waiting(app, [request])
        moved = text("UPDATE cards SET board_id = :board, list_id = :list")
        await session.execute(moved, {"board": other, "list": there})
    await refused(request, 409, "This changed while you worked. Try again.")


async def test_a_person_removed_while_being_assigned_is_left_on_no_card(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    board = await make_board(ada, team)
    card = await add_card(ada, (await lists_of(ada, board))[0])
    bob = await user_id(app, "bob")
    # The removal has taken Bob's cards but not yet finished when the assignment starts.
    async with holding(app, "LOCK TABLE team_members IN SHARE MODE"):
        removing = asyncio.ensure_future(ada.delete(f"/api/teams/{team}/people/{bob}"))
        await waiting(app, [removing])
        assigning = asyncio.ensure_future(ada.post(f"/api/cards/{card}/people/{bob}"))
        await waiting(app, [removing, assigning])
    await ok(removing)
    await refused(assigning, 422, NO_PERSON)
    assert (await card_of(ada, card))["people_ids"] == []


async def test_removing_a_person_takes_them_off_this_teams_cards_only(
    app: FastAPI, join: Join
) -> None:
    ada, bob = await join("ada"), await join("bob")
    me = await user_id(app, "bob")
    cards = []
    teams = []
    for name in ("One", "Two"):
        team = await make_team(ada, name)
        await add(app, team, "bob", "member")
        card = await add_card(ada, (await lists_of(ada, await make_board(ada, team)))[0])
        await ok(ada.post(f"/api/cards/{card}/people/{me}"))
        cards.append(card)
        teams.append(team)
    await ok(bob.post(f"/api/cards/{cards[0]}/comments", json={"text": "Mine"}))
    await ok(bob.delete(f"/api/teams/{teams[0]}/people/{me}"))
    first, second = [await card_of(ada, card) for card in cards]
    assert (first["people_ids"], second["people_ids"]) == ([], [str(me)])
    assert first["comment_count"] == 1
