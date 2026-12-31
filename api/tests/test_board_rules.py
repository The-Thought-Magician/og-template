"""Rules on a board: who makes and deletes them, and what they do when a card changes."""

from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select
from test_boards import add_label, lists_of, make_board, ok, refused
from test_teams import Join, add, make_team, user_id

from app.config import Settings
from app.models import BoardRule


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.boards_enabled = True
    return settings


NOT_ON_BOARD = "Every list and label must be on this board."
NOT_ALLOWED = "Your role in this team does not allow that."
NO_BOARD = "That board does not exist."
NO_RULE = "That rule does not exist."
NO_PERSON = "That person is not in the team."
FULL = "A board holds 50 rules. Delete some first."


async def rules_of(client: AsyncClient, board: str) -> list[dict[str, Any]]:
    return (await ok(client.get(f"/api/boards/{board}/rules"))).json()


async def make_rule(
    client: AsyncClient, board: str, trigger: dict[str, Any], action: dict[str, Any]
) -> dict[str, Any]:
    response = await ok(
        client.post(f"/api/boards/{board}/rules", json={"trigger": trigger, "action": action})
    )
    assert response.status_code == 201
    return response.json()


def fill(body: dict[str, Any], ids: dict[str, Any]) -> dict[str, Any]:
    """Swaps the placeholders LIST, LABEL and PERSON for real ids."""
    return {key: value if key == "kind" else ids.get(value, value) for key, value in body.items()}


async def test_a_rule_is_made_listed_and_deleted(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo, doing = (await lists_of(ada, board))[:2]
    made = await make_rule(
        ada, board, {"kind": "created", "list_id": todo}, {"kind": "move", "to_list_id": doing}
    )
    assert made == {
        "id": made["id"],
        "trigger": {"kind": "created", "list_id": todo},
        "action": {"kind": "move", "to_list_id": doing},
    }
    assert await rules_of(ada, board) == [made]
    await ok(ada.delete(f"/api/rules/{made['id']}"))
    assert await rules_of(ada, board) == []


TRIGGERS: list[dict[str, Any]] = [
    {"kind": "created", "list_id": "LIST"},
    {"kind": "moved", "list_id": "LIST"},
    {"kind": "labelled", "label_id": "LABEL"},
    {"kind": "checklists_done", "list_id": "LIST"},
]
ACTIONS: list[dict[str, Any]] = [
    {"kind": "move", "to_list_id": "LIST"},
    {"kind": "label", "with_label_id": "LABEL"},
    {"kind": "unlabel", "with_label_id": "LABEL"},
    {"kind": "assign", "user_id": "PERSON"},
    {"kind": "tick"},
    {"kind": "done"},
    {"kind": "due_in", "days": 0},
    {"kind": "due_in", "days": 365},
    {"kind": "archive"},
]


@pytest.mark.parametrize("trigger", TRIGGERS)
@pytest.mark.parametrize("action", ACTIONS)
async def test_every_trigger_and_action_is_accepted_and_read_back(
    app: FastAPI, join: Join, trigger: dict[str, Any], action: dict[str, Any]
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    await join("bob")
    await add(app, team, "bob", "member")
    board = await make_board(ada, team)
    ids = {
        "LIST": (await lists_of(ada, board))[0],
        "LABEL": await add_label(ada, board),
        "PERSON": str(await user_id(app, "bob")),
    }
    made = await make_rule(ada, board, fill(trigger, ids), fill(action, ids))
    assert made["trigger"] == fill(trigger, ids)
    assert made["action"] == fill(action, ids)


@pytest.mark.parametrize(
    ("trigger", "action"),
    [
        ({"kind": "created"}, {"kind": "tick"}),
        ({"kind": "created", "list_id": "LIST", "label_id": "LABEL"}, {"kind": "tick"}),
        ({"kind": "explode", "list_id": "LIST"}, {"kind": "tick"}),
        ({"kind": "labelled", "list_id": "LIST"}, {"kind": "tick"}),
        ({"kind": "moved", "list_id": "LIST"}, {"kind": "move"}),
        ({"kind": "moved", "list_id": "LIST"}, {"kind": "move", "to_list_id": "LIST", "days": 2}),
        ({"kind": "moved", "list_id": "LIST"}, {"kind": "due_in"}),
        ({"kind": "moved", "list_id": "LIST"}, {"kind": "due_in", "days": 366}),
        ({"kind": "moved", "list_id": "LIST"}, {"kind": "due_in", "days": -1}),
        ({"kind": "moved", "list_id": "LIST"}, {"kind": "tick", "user_id": "PERSON"}),
        ({"kind": "moved", "list_id": "LIST"}, {"kind": "explode"}),
    ],
)
async def test_a_rule_with_a_missing_or_extra_field_is_refused(
    app: FastAPI, join: Join, trigger: dict[str, Any], action: dict[str, Any]
) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    ids = {"LIST": (await lists_of(ada, board))[0], "LABEL": str(UUID(int=1)), "PERSON": ""}
    body = {"trigger": fill(trigger, ids), "action": fill(action, ids)}
    response = await ada.post(f"/api/boards/{board}/rules", json=body)
    assert response.status_code == 422
    assert await rules_of(ada, board) == []


async def test_a_rule_body_with_an_extra_top_level_field_is_refused(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    body = {"trigger": {"kind": "checklists_done"}, "action": {"kind": "tick"}, "name": "x"}
    assert (await ada.post(f"/api/boards/{board}/rules", json=body)).status_code == 422
    assert await rules_of(ada, board) == []


async def test_a_checklists_rule_may_name_no_list(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    made = await make_rule(ada, board, {"kind": "checklists_done"}, {"kind": "archive"})
    assert made["trigger"] == {"kind": "checklists_done", "list_id": None}


async def test_due_in_takes_zero_to_365_days(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    trigger = {"kind": "checklists_done"}
    for days in (0, 365):
        made = await make_rule(ada, board, trigger, {"kind": "due_in", "days": days})
        assert made["action"] == {"kind": "due_in", "days": days}
    for days in (-1, 366):
        body = {"trigger": trigger, "action": {"kind": "due_in", "days": days}}
        assert (await ada.post(f"/api/boards/{board}/rules", json=body)).status_code == 422
    assert len(await rules_of(ada, board)) == 2


async def test_ids_from_another_board_or_team_are_refused(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    board = await make_board(ada, team)
    other_board = await make_board(ada, team, "Other")
    outside = await make_board(ada, await make_team(ada, "Else"))
    todo = (await lists_of(ada, board))[0]
    other_list = (await lists_of(ada, other_board))[0]
    outside_list = (await lists_of(ada, outside))[0]
    other_label = await add_label(ada, other_board)
    trigger = {"kind": "created", "list_id": todo}
    cases: list[tuple[dict[str, Any], dict[str, Any]]] = [
        ({"kind": "created", "list_id": other_list}, {"kind": "tick"}),
        ({"kind": "created", "list_id": outside_list}, {"kind": "tick"}),
        ({"kind": "created", "list_id": str(UUID(int=2))}, {"kind": "tick"}),
        ({"kind": "labelled", "label_id": other_label}, {"kind": "tick"}),
        (trigger, {"kind": "move", "to_list_id": other_list}),
        (trigger, {"kind": "label", "with_label_id": other_label}),
        (trigger, {"kind": "unlabel", "with_label_id": other_label}),
    ]
    for body_trigger, body_action in cases:
        body = {"trigger": body_trigger, "action": body_action}
        await refused(ada.post(f"/api/boards/{board}/rules", json=body), 422, NOT_ON_BOARD)
    assert await rules_of(ada, board) == []


async def test_a_person_must_be_in_the_team_to_be_assigned(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    await join("bob")
    await join("cyd")
    board = await make_board(ada, team)
    todo = (await lists_of(ada, board))[0]
    trigger = {"kind": "created", "list_id": todo}
    action = {"kind": "assign", "user_id": str(await user_id(app, "bob"))}
    body = {"trigger": trigger, "action": action}
    await refused(ada.post(f"/api/boards/{board}/rules", json=body), 422, NO_PERSON)
    await add(app, await make_team(ada, "Else"), "cyd", "member")
    action = {"kind": "assign", "user_id": str(await user_id(app, "cyd"))}
    body = {"trigger": trigger, "action": action}
    await refused(ada.post(f"/api/boards/{board}/rules", json=body), 422, NO_PERSON)
    await add(app, team, "bob", "member")
    await make_rule(
        ada, board, trigger, {"kind": "assign", "user_id": str(await user_id(app, "bob"))}
    )


async def test_a_board_holds_fifty_rules_and_no_more(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo = (await lists_of(ada, board))[0]
    async with app.state.sessions.begin() as session:
        session.add_all(
            [
                BoardRule(
                    board_id=UUID(board), trigger="created", list_id=UUID(todo), action="tick"
                )
                for _ in range(50)
            ]
        )
    trigger = {"kind": "created", "list_id": todo}
    body = {"trigger": trigger, "action": {"kind": "done"}}
    await refused(ada.post(f"/api/boards/{board}/rules", json=body), 409, FULL)
    async with app.state.sessions() as session:
        first = await session.scalar(select(BoardRule.id).limit(1))
    await ok(ada.delete(f"/api/rules/{first}"))
    await make_rule(ada, board, trigger, {"kind": "done"})
    async with app.state.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(BoardRule)) == 50


async def test_every_role_on_every_rule_route(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    vi, mo, out = await join("vi"), await join("mo"), await join("out")
    await add(app, team, "vi", "viewer")
    await add(app, team, "mo", "member")
    board = await make_board(ada, team)
    todo = (await lists_of(ada, board))[0]
    trigger = {"kind": "created", "list_id": todo}
    body = {"trigger": trigger, "action": {"kind": "tick"}}
    rule = (await make_rule(ada, board, trigger, {"kind": "tick"}))["id"]
    assert (await vi.get(f"/api/boards/{board}/rules")).status_code == 200
    await refused(vi.post(f"/api/boards/{board}/rules", json=body), 403, NOT_ALLOWED)
    await refused(vi.delete(f"/api/rules/{rule}"), 403, NOT_ALLOWED)
    await refused(out.get(f"/api/boards/{board}/rules"), 404, NO_BOARD)
    await refused(out.post(f"/api/boards/{board}/rules", json=body), 404, NO_BOARD)
    await refused(out.delete(f"/api/rules/{rule}"), 404, NO_BOARD)
    await refused(mo.delete(f"/api/rules/{UUID(int=3)}"), 404, NO_RULE)
    await ok(mo.delete(f"/api/rules/{rule}"))
    assert await rules_of(ada, board) == []
