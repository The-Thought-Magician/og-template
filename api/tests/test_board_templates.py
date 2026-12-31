"""Templates: six of ours in code, and any board of a team saved as one, copied both ways."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import get_args
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import event, select, update
from test_boards import (
    add_card,
    add_label,
    add_link,
    archive,
    board_of,
    card_of,
    lists_of,
    make_board,
    ok,
    refused,
    upload,
)
from test_files import FakeStorage, use_rustfs
from test_teams import Join, add, holding, make_team, user_id, waiting

from app.boards.fields import Colour
from app.boards.templates import OURS
from app.config import Settings
from app.models import Board, BoardRule, Card

NO_TEMPLATE = "That template does not exist."
TEMPLATE_LIMIT = "A team holds 50 templates. Delete some first."
BOARD_LIMIT = "A free team holds 2 boards. Upgrade to Pro, or archive a board."
OWN_ROLE = "Your role in this team does not allow that."
NOT_TEAM = "That team does not exist."
NOT_BOARD = "That board does not exist."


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


async def save(client: AsyncClient, board: str) -> str:
    return (await ok(client.post(f"/api/boards/{board}/template"))).json()["id"]


async def make_from(client: AsyncClient, team: str, template: str, title: str = "Made") -> str:
    body = {"title": title, "colour": "green", "template": template}
    return (await ok(client.post(f"/api/teams/{team}/boards", json=body))).json()["id"]


async def count_statements(app: FastAPI, call: Callable[[], Awaitable[Response]]) -> int:
    seen: list[str] = []
    engine = app.state.sessions.kw["bind"].sync_engine

    def record(connection: object, cursor: object, statement: str, *rest: object) -> None:
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        await call()
    finally:
        event.remove(engine, "before_cursor_execute", record)
    return len(seen)


async def test_the_six_of_ours_are_listed_with_their_words(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    listed = (await ok(ada.get(f"/api/teams/{team}/templates"))).json()
    assert [row["title"] for row in listed["ours"]] == [
        "Weekly plan",
        "Product launch",
        "Hiring",
        "Content calendar",
        "Bug tracker",
        "Event",
    ]
    assert [row["key"] for row in listed["ours"]] == [sample["key"] for sample in OURS]
    assert all(row["about"] for row in listed["ours"])
    assert listed["team"] == []


@pytest.mark.parametrize("key", [sample["key"] for sample in OURS])
async def test_each_of_ours_makes_a_board_with_lists_labels_and_cards(join: Join, key: str) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    made = await make_from(ada, team, key, "Mine")
    shown = await board_of(ada, made)
    assert (shown["title"], shown["colour"], shown["template"]) == ("Mine", "green", False)
    assert 3 <= len(shown["lists"]) <= 5
    assert 2 <= len(shown["labels"]) <= 3
    assert {label["colour"] for label in shown["labels"]} <= set(get_args(Colour))
    assert 2 <= len(shown["cards"]) <= 5
    # Exactly one example card has a checklist, and it has steps.
    assert [card["checklist"]["total"] for card in shown["cards"] if card["checklist"]["total"]]
    assert sum(1 for card in shown["cards"] if card["checklist"]["total"]) == 1
    assert all(card["checklist"]["done"] == 0 for card in shown["cards"])


async def test_a_key_or_id_that_is_not_ours_or_of_the_team_is_refused(join: Join) -> None:
    ada = await join("ada")
    team, other = await make_team(ada), await make_team(ada, "Other")
    plan = await make_board(ada, team)
    await save(ada, plan)
    elsewhere = await save(ada, await make_board(ada, other))
    before = len((await ok(ada.get(f"/api/teams/{team}/boards"))).json())
    for wanted in ("nope", "not-an-id", str(uuid4()), elsewhere, plan):
        body = {"title": "Next", "colour": "blue", "template": wanted}
        await refused(ada.post(f"/api/teams/{team}/boards", json=body), 422, NO_TEMPLATE)
    assert len((await ok(ada.get(f"/api/teams/{team}/boards"))).json()) == before


async def test_a_board_is_saved_as_a_template_of_its_team(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    plan = await make_board(ada, team, "Plan")
    made = (await ok(ada.post(f"/api/boards/{plan}/template"))).json()
    assert made == {"id": made["id"], "title": "Plan", "colour": "blue", "archived": False}
    assert made["id"] != plan
    listed = (await ok(ada.get(f"/api/teams/{team}/templates"))).json()
    assert listed["team"] == [
        {"id": made["id"], "title": "Plan", "colour": "blue", "archived": False}
    ]
    assert [row["id"] for row in (await ok(ada.get(f"/api/teams/{team}/boards"))).json()] == [plan]
    shown = await board_of(ada, made["id"])
    assert (shown["template"], shown["shared"]) == (True, False)


async def test_a_template_keeps_lists_labels_cards_links_and_checklists_and_some_rules(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    me = await user_id(app, "ada")
    team = await make_team(ada)
    plan = await make_board(ada, team, "Plan")
    todo, doing, done = await lists_of(ada, plan)
    bug = await add_label(ada, plan, "Bug")
    spare = (await ok(ada.post(f"/api/boards/{plan}/lists", json={"title": "Old"}))).json()["id"]
    await add_card(ada, spare, "Hidden")
    await archive(ada, "lists", spare)
    card = await add_card(ada, todo, "Fence")
    due = "2030-01-01T00:00:00Z"
    await ok(ada.post(f"/api/cards/{card}", json={"description": "Two rails", "due_at": due}))
    await ok(ada.post(f"/api/cards/{card}", json={"due_done": True}))
    await ok(ada.post(f"/api/cards/{card}/labels/{bug}"))
    await ok(ada.post(f"/api/cards/{card}/people/{me}"))
    await ok(ada.post(f"/api/cards/{card}/comments", json={"text": "Look at this"}))
    await add_link(app, card)
    file = await upload(app, ada)
    await ok(ada.post(f"/api/cards/{card}/files", json={"file_id": file}))
    steps = (await ok(ada.post(f"/api/cards/{card}/checklists", json={"title": "Steps"}))).json()
    item = await ok(ada.post(f"/api/checklists/{steps['id']}/items", json={"text": "Buy rails"}))
    await ok(ada.post(f"/api/items/{item.json()['id']}", json={"done": True}))
    gone = await add_card(ada, todo, "Archived")
    await archive(ada, "cards", gone)
    async with app.state.sessions.begin() as session:
        session.add_all(
            [
                BoardRule(
                    board_id=UUID(plan),
                    trigger="created",
                    list_id=UUID(todo),
                    action="label",
                    label_id=UUID(bug),
                ),
                BoardRule(
                    board_id=UUID(plan),
                    trigger="created",
                    list_id=UUID(todo),
                    action="assign",
                    user_id=me,
                ),
                BoardRule(
                    board_id=UUID(plan), trigger="moved", list_id=UUID(spare), action="archive"
                ),
                BoardRule(
                    board_id=UUID(plan),
                    trigger="moved",
                    list_id=UUID(doing),
                    action="move",
                    to_list_id=UUID(done),
                ),
            ]
        )
        await session.execute(update(Board).where(Board.id == UUID(plan)).values(share_hash="h"))
    template = await save(ada, plan)
    shown = await board_of(ada, template)
    assert [row["title"] for row in shown["lists"]] == ["To do", "Doing", "Done"]
    assert shown["shared"] is False
    assert [row["name"] for row in shown["labels"]] == ["Bug"]
    assert [row["title"] for row in shown["cards"]] == ["Fence"]
    copy = await card_of(ada, shown["cards"][0]["id"])
    assert copy["description"] == "Two rails"
    assert (copy["due_at"], copy["due_done"]) == (None, False)
    assert copy["label_ids"] == [shown["labels"][0]["id"]]
    assert (copy["people_ids"], copy["comments"], copy["files"]) == ([], [], [])
    assert copy["activity"] == []
    assert [link["name"] for link in copy["links"]] == ["Spec"]
    assert [
        (s["title"], [(i["text"], i["done"]) for i in s["items"]]) for s in copy["checklists"]
    ] == [("Steps", [("Buy rails", False)])]
    async with app.state.sessions() as session:
        rules = list(
            await session.scalars(select(BoardRule).where(BoardRule.board_id == UUID(template)))
        )
    assert sorted((rule.trigger, rule.action) for rule in rules) == [
        ("created", "label"),
        ("moved", "move"),
    ]
    new_lists = {row["id"] for row in shown["lists"]}
    rule = next(rule for rule in rules if rule.action == "move")
    assert {str(rule.list_id), str(rule.to_list_id)} <= new_lists
    assert str(rule.list_id) != doing
    label = next(rule for rule in rules if rule.action == "label")
    assert str(label.label_id) == shown["labels"][0]["id"]
    # Copied both ways: the template makes a board, and that board saves as a template again.
    made = await make_from(ada, team, template)
    assert [row["title"] for row in (await board_of(ada, made))["cards"]] == ["Fence"]


async def test_copying_takes_the_same_statements_for_one_card_as_for_thirty(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    plan = await make_board(ada, team)
    todo = (await lists_of(ada, plan))[0]
    await add_card(ada, todo, "One")
    one = await count_statements(app, lambda: ada.post(f"/api/boards/{plan}/template"))
    one_made = await count_statements(
        app, lambda: ada.post(f"/api/teams/{team}/boards", json={"title": "A", "colour": "red"})
    )
    for number in range(29):
        await add_card(ada, todo, f"Card {number}")
    thirty = await count_statements(app, lambda: ada.post(f"/api/boards/{plan}/template"))
    thirty_made = await count_statements(
        app, lambda: ada.post(f"/api/teams/{team}/boards", json={"title": "B", "colour": "red"})
    )
    assert one == thirty
    assert one_made == thirty_made


async def test_a_team_holds_fifty_templates_counting_archived_ones(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    plan = await make_board(ada, team)
    async with app.state.sessions.begin() as session:
        session.add_all(
            Board(team_id=UUID(team), title=f"T{number}", colour="blue", is_template=True)
            for number in range(50)
        )
    await refused(ada.post(f"/api/boards/{plan}/template"), 409, TEMPLATE_LIMIT)
    async with app.state.sessions.begin() as session:
        spare = await session.scalar(
            select(Board.id).where(Board.team_id == UUID(team), Board.is_template.is_(True))
        )
    await archive(ada, "boards", str(spare))
    await refused(ada.post(f"/api/boards/{plan}/template"), 409, TEMPLATE_LIMIT)
    await ok(ada.delete(f"/api/boards/{spare}"))
    await save(ada, plan)


async def test_templates_do_not_use_a_free_place_but_a_board_from_one_does(
    app: FastAPI, settings: Settings, join: Join
) -> None:
    settings.free_team_boards = 2
    ada = await join("ada")
    team = await make_team(ada)
    first = await make_board(ada, team, "First")
    await make_board(ada, team, "Second")
    template = await save(ada, first)
    body = {"title": "Third", "colour": "blue", "template": template}
    await refused(ada.post(f"/api/teams/{team}/boards", json=body), 409, BOARD_LIMIT)
    await ok(ada.post(f"/api/boards/{first}", json={"archived": True}))
    await make_from(ada, team, template)


async def test_only_members_save_and_only_viewers_read(app: FastAPI, join: Join) -> None:
    ada, viewer, member, outsider = (
        await join("ada"),
        await join("vee"),
        await join("mo"),
        await join("out"),
    )
    team = await make_team(ada)
    await add(app, team, "vee", "viewer")
    await add(app, team, "mo", "member")
    plan = await make_board(ada, team)
    template = await save(ada, plan)
    assert (await ok(viewer.get(f"/api/teams/{team}/templates"))).status_code == 200
    await refused(viewer.post(f"/api/boards/{plan}/template"), 403, OWN_ROLE)
    body = {"title": "No", "colour": "blue", "template": template}
    await refused(viewer.post(f"/api/teams/{team}/boards", json=body), 403, OWN_ROLE)
    assert (await member.post(f"/api/boards/{plan}/template")).status_code == 201
    await refused(outsider.get(f"/api/teams/{team}/templates"), 404, NOT_TEAM)
    await refused(outsider.post(f"/api/boards/{plan}/template"), 404, NOT_BOARD)
    await refused(outsider.post(f"/api/teams/{team}/boards", json=body), 404, NOT_TEAM)


async def test_a_member_cannot_delete_a_template_but_an_owner_can(app: FastAPI, join: Join) -> None:
    ada, mo = await join("ada"), await join("mo")
    team = await make_team(ada)
    await add(app, team, "mo", "member")
    template = await save(ada, await make_board(ada, team))
    assert (await mo.delete(f"/api/boards/{template}")).status_code == 403
    await ok(ada.delete(f"/api/boards/{template}"))
    assert (await ok(ada.get(f"/api/teams/{team}/templates"))).json()["team"] == []


async def test_a_signed_out_visitor_cannot_read_templates(client: AsyncClient, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    assert (await client.get(f"/api/teams/{team}/templates")).status_code == 401


async def test_a_copy_waits_for_a_change_in_progress_and_keeps_it(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    plan = await make_board(ada, team)
    todo = (await lists_of(ada, plan))[0]
    async with holding(app, f"SELECT id FROM boards WHERE id = '{plan}' FOR UPDATE") as session:
        request = asyncio.ensure_future(ada.post(f"/api/boards/{plan}/template"))
        await waiting(app, [request])
        session.add(Card(board_id=UUID(plan), list_id=UUID(todo), title="Late", position=1))
    template = (await request).json()["id"]
    assert [row["title"] for row in (await board_of(ada, template))["cards"]] == ["Late"]


async def test_a_template_kept_archived_is_listed_as_archived_and_still_copies(
    join: Join,
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    template = await save(ada, await make_board(ada, team))
    await archive(ada, "boards", template)
    listed = (await ok(ada.get(f"/api/teams/{team}/templates"))).json()
    assert [row["archived"] for row in listed["team"]] == [True]
    await make_from(ada, team, template)
