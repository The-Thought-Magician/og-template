"""Rules on a board: who makes and deletes them, and what they do when a card changes."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import delete, func, select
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
)
from test_teams import Join, add, holding, make_team, user_id, waiting

from app.config import Settings
from app.models import BoardRule, TeamMember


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


def rule_lines(shown: dict[str, Any]) -> list[str]:
    """The names of the activity lines that rules wrote, oldest first."""
    return sorted(line["name"] for line in shown["activity"] if line["kind"] == "rule")


async def test_a_rule_moves_a_new_card_to_the_end_of_its_list(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo, doing = (await lists_of(ada, board))[:2]
    await add_card(ada, doing, "Already")
    trigger = {"kind": "created", "list_id": todo}
    await make_rule(ada, board, trigger, {"kind": "move", "to_list_id": doing})
    await add_card(ada, doing, "Direct")
    card = await add_card(ada, todo, "New")
    shown = await card_of(ada, card)
    assert shown["list_id"] == doing
    assert rule_lines(shown) == ["move"]
    cards = (await board_of(ada, board))["cards"]
    assert [row["title"] for row in cards if row["list_id"] == doing] == [
        "Already",
        "Direct",
        "New",
    ]


async def test_a_move_rule_passes_over_its_own_list_and_an_archived_one(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo, doing = (await lists_of(ada, board))[:2]
    trigger = {"kind": "created", "list_id": todo}
    await make_rule(ada, board, trigger, {"kind": "move", "to_list_id": todo})
    await make_rule(ada, board, trigger, {"kind": "move", "to_list_id": doing})
    await archive(ada, "lists", doing)
    card = await add_card(ada, todo, "New")
    shown = await card_of(ada, card)
    assert shown["list_id"] == todo
    assert rule_lines(shown) == []


async def test_rules_run_oldest_first(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    first, second = await make_board(ada, team, "First"), await make_board(ada, team, "Second")
    trigger = {"kind": "created", "list_id": (await lists_of(ada, first))[0]}
    bug_one = await add_label(ada, first, "Bug")
    bug_two = await add_label(ada, second, "Bug")
    await make_rule(ada, first, trigger, {"kind": "label", "with_label_id": bug_one})
    await make_rule(ada, first, trigger, {"kind": "unlabel", "with_label_id": bug_one})
    todo_two = (await lists_of(ada, second))[0]
    await make_rule(
        ada,
        second,
        {"kind": "created", "list_id": todo_two},
        {"kind": "unlabel", "with_label_id": bug_two},
    )
    await make_rule(
        ada,
        second,
        {"kind": "created", "list_id": todo_two},
        {"kind": "label", "with_label_id": bug_two},
    )
    gone = await card_of(ada, await add_card(ada, trigger["list_id"]))
    kept = await card_of(ada, await add_card(ada, todo_two))
    assert gone["label_ids"] == []
    assert kept["label_ids"] == [bug_two]


async def test_a_label_rule_skips_a_label_already_there_and_unlabel_skips_a_missing_one(
    join: Join,
) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo = (await lists_of(ada, board))[0]
    bug, urgent = await add_label(ada, board, "Bug"), await add_label(ada, board, "Urgent")
    trigger = {"kind": "created", "list_id": todo}
    await make_rule(ada, board, trigger, {"kind": "label", "with_label_id": bug})
    await make_rule(ada, board, trigger, {"kind": "label", "with_label_id": bug})
    await make_rule(ada, board, trigger, {"kind": "unlabel", "with_label_id": urgent})
    shown = await card_of(ada, await add_card(ada, todo))
    assert shown["label_ids"] == [bug]
    assert rule_lines(shown) == ["label"]


async def test_an_assign_rule_adds_a_member_once(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    await join("bob")
    await add(app, team, "bob", "member")
    board = await make_board(ada, team)
    todo = (await lists_of(ada, board))[0]
    bob = str(await user_id(app, "bob"))
    trigger = {"kind": "created", "list_id": todo}
    await make_rule(ada, board, trigger, {"kind": "assign", "user_id": bob})
    await make_rule(ada, board, trigger, {"kind": "assign", "user_id": bob})
    shown = await card_of(ada, await add_card(ada, todo))
    assert shown["people_ids"] == [bob]
    assert rule_lines(shown) == ["assign"]


async def test_a_tick_rule_ticks_every_item_and_a_rule_with_nothing_open_is_passed_over(
    join: Join,
) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo = (await lists_of(ada, board))[0]
    bug, other = await add_label(ada, board, "Bug"), await add_label(ada, board, "Other")
    await make_rule(ada, board, {"kind": "labelled", "label_id": bug}, {"kind": "tick"})
    await make_rule(ada, board, {"kind": "labelled", "label_id": other}, {"kind": "tick"})
    card = await add_card(ada, todo)
    first = (await ok(ada.post(f"/api/cards/{card}/checklists", json={"title": "One"}))).json()
    second = (await ok(ada.post(f"/api/cards/{card}/checklists", json={"title": "Two"}))).json()
    for checklist, text in ((first, "a"), (first, "b"), (second, "c")):
        await ok(ada.post(f"/api/checklists/{checklist['id']}/items", json={"text": text}))
    await ok(ada.post(f"/api/cards/{card}/labels/{bug}"))
    shown = await card_of(ada, card)
    assert shown["checklist"] == {"done": 3, "total": 3}
    assert rule_lines(shown) == ["tick"]
    await ok(ada.post(f"/api/cards/{card}/labels/{other}"))
    assert rule_lines(await card_of(ada, card)) == ["tick"]


async def test_a_done_rule_marks_a_due_date_done_and_skips_a_card_without_one(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo = (await lists_of(ada, board))[0]
    bug = await add_label(ada, board, "Bug")
    await make_rule(ada, board, {"kind": "labelled", "label_id": bug}, {"kind": "done"})
    none = await add_card(ada, todo, "None")
    dated = await add_card(ada, todo, "Dated")
    done = await add_card(ada, todo, "Done")
    due = "2026-12-31T10:00:00Z"
    await ok(ada.post(f"/api/cards/{dated}", json={"due_at": due}))
    await ok(ada.post(f"/api/cards/{done}", json={"due_at": due, "due_done": True}))
    for card in (none, dated, done):
        await ok(ada.post(f"/api/cards/{card}/labels/{bug}"))
    assert (await card_of(ada, none))["due_done"] is False
    assert rule_lines(await card_of(ada, none)) == []
    assert (await card_of(ada, dated))["due_done"] is True
    assert rule_lines(await card_of(ada, dated)) == ["done"]
    assert rule_lines(await card_of(ada, done)) == []


async def test_a_due_in_rule_sets_the_due_date_that_many_days_from_now(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo = (await lists_of(ada, board))[0]
    await make_rule(ada, board, {"kind": "created", "list_id": todo}, {"kind": "due_in", "days": 3})
    shown = await card_of(ada, await add_card(ada, todo))
    due = datetime.fromisoformat(shown["due_at"])
    assert abs(due - (datetime.now(UTC) + timedelta(days=3))) < timedelta(minutes=1)
    assert rule_lines(shown) == ["due_in"]


async def test_a_due_in_rule_on_a_done_card_makes_the_new_date_open(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo = (await lists_of(ada, board))[0]
    bug = await add_label(ada, board, "Bug")
    await make_rule(
        ada, board, {"kind": "labelled", "label_id": bug}, {"kind": "due_in", "days": 3}
    )
    card = await add_card(ada, todo, "Finished")
    await ok(
        ada.post(f"/api/cards/{card}", json={"due_at": "2026-01-01T10:00:00Z", "due_done": True})
    )
    await ok(ada.post(f"/api/cards/{card}/labels/{bug}"))
    shown = await card_of(ada, card)
    assert shown["due_done"] is False
    assert rule_lines(shown) == ["due_in"]


async def test_an_archive_rule_archives_and_a_card_already_archived_is_left_alone(
    join: Join,
) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo = (await lists_of(ada, board))[0]
    bug = await add_label(ada, board, "Bug")
    await make_rule(ada, board, {"kind": "created", "list_id": todo}, {"kind": "archive"})
    await make_rule(
        ada, board, {"kind": "created", "list_id": todo}, {"kind": "label", "with_label_id": bug}
    )
    archived = await card_of(ada, await add_card(ada, todo))
    assert archived["archived"] is True
    assert archived["label_ids"] == []
    assert rule_lines(archived) == ["archive"]
    await make_rule(
        ada, board, {"kind": "labelled", "label_id": bug}, {"kind": "due_in", "days": 1}
    )
    card = await add_card(ada, todo, "Late")
    await archive(ada, "cards", card)
    await ok(ada.post(f"/api/cards/{card}/labels/{bug}"))
    assert (await card_of(ada, card))["due_at"] is None


async def test_a_moved_rule_runs_when_a_card_changes_list_and_not_when_it_stays(
    join: Join,
) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo, doing = (await lists_of(ada, board))[:2]
    spare = await add_label(ada, board, "Spare")
    await make_rule(
        ada, board, {"kind": "moved", "list_id": doing}, {"kind": "label", "with_label_id": spare}
    )
    card = await add_card(ada, todo)
    await ok(ada.post(f"/api/cards/{card}/move", json={"list_id": todo, "before": None}))
    assert (await card_of(ada, card))["label_ids"] == []
    await ok(ada.post(f"/api/cards/{card}/move", json={"list_id": doing, "before": None}))
    shown = await card_of(ada, card)
    assert shown["label_ids"] == [spare]
    assert rule_lines(shown) == ["label"]


async def test_a_card_moved_to_another_board_runs_that_boards_moved_rules(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    here, there = await make_board(ada, team, "Here"), await make_board(ada, team, "There")
    todo = (await lists_of(ada, here))[0]
    there_doing = (await lists_of(ada, there))[1]
    there_bug = await add_label(ada, there, "Bug")
    await make_rule(
        ada,
        there,
        {"kind": "moved", "list_id": there_doing},
        {"kind": "label", "with_label_id": there_bug},
    )
    card = await add_card(ada, todo)
    await ok(ada.post(f"/api/cards/{card}/move", json={"list_id": there_doing, "before": None}))
    shown = await card_of(ada, card)
    assert shown["board_id"] == there
    assert shown["label_ids"] == [there_bug]


async def test_a_labelled_rule_runs_when_a_label_is_added_and_not_when_it_was_there(
    join: Join,
) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo = (await lists_of(ada, board))[0]
    bug, urgent = await add_label(ada, board, "Bug"), await add_label(ada, board, "Urgent")
    spare = await add_label(ada, board, "Spare")
    await make_rule(
        ada,
        board,
        {"kind": "labelled", "label_id": bug},
        {"kind": "label", "with_label_id": urgent},
    )
    await make_rule(ada, board, {"kind": "labelled", "label_id": spare}, {"kind": "tick"})
    card = await add_card(ada, todo)
    await ok(ada.post(f"/api/cards/{card}/labels/{bug}"))
    await ok(ada.post(f"/api/cards/{card}/labels/{bug}"))
    shown = await card_of(ada, card)
    assert sorted(shown["label_ids"]) == sorted([bug, urgent])
    assert rule_lines(shown) == ["label"]


async def test_a_checklists_rule_runs_on_the_last_open_item_only(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo, doing = (await lists_of(ada, board))[:2]
    await make_rule(ada, board, {"kind": "checklists_done"}, {"kind": "due_in", "days": 1})
    await make_rule(ada, board, {"kind": "checklists_done", "list_id": doing}, {"kind": "tick"})
    await make_rule(
        ada, board, {"kind": "checklists_done", "list_id": todo}, {"kind": "due_in", "days": 2}
    )
    card = await add_card(ada, todo)
    checklist = (
        await ok(ada.post(f"/api/cards/{card}/checklists", json={"title": "Steps"}))
    ).json()
    first, second = [
        (
            await ok(ada.post(f"/api/checklists/{checklist['id']}/items", json={"text": text}))
        ).json()["id"]
        for text in ("a", "b")
    ]

    async def tick(item: str, done: bool) -> None:
        await ok(ada.post(f"/api/items/{item}", json={"done": done}))

    await tick(first, True)
    assert rule_lines(await card_of(ada, card)) == []
    await tick(second, True)
    assert rule_lines(await card_of(ada, card)) == ["due_in", "due_in"]
    await tick(second, True)
    assert len(rule_lines(await card_of(ada, card))) == 2
    await tick(second, False)
    await tick(second, True)
    assert len(rule_lines(await card_of(ada, card))) == 4


async def test_a_rule_never_starts_another_rule(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo = (await lists_of(ada, board))[0]
    bug = await add_label(ada, board, "Bug")
    await make_rule(
        ada, board, {"kind": "created", "list_id": todo}, {"kind": "label", "with_label_id": bug}
    )
    await make_rule(ada, board, {"kind": "labelled", "label_id": bug}, {"kind": "archive"})
    shown = await card_of(ada, await add_card(ada, todo))
    assert shown["label_ids"] == [bug]
    assert shown["archived"] is False
    assert rule_lines(shown) == ["label"]


async def test_a_move_made_by_a_rule_does_not_start_a_moved_rule(join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    todo, doing = (await lists_of(ada, board))[:2]
    spare = await add_label(ada, board, "Spare")
    await make_rule(
        ada, board, {"kind": "created", "list_id": todo}, {"kind": "move", "to_list_id": doing}
    )
    await make_rule(
        ada, board, {"kind": "moved", "list_id": doing}, {"kind": "label", "with_label_id": spare}
    )
    shown = await card_of(ada, await add_card(ada, todo))
    assert shown["list_id"] == doing
    assert shown["label_ids"] == []
    assert rule_lines(shown) == ["move"]


async def test_a_person_leaving_at_the_same_time_is_not_assigned(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    await join("bob")
    await add(app, team, "bob", "member")
    board = await make_board(ada, team)
    todo = (await lists_of(ada, board))[0]
    bob = await user_id(app, "bob")
    await make_rule(
        ada, board, {"kind": "created", "list_id": todo}, {"kind": "assign", "user_id": str(bob)}
    )
    async with holding(app, f"SELECT id FROM teams WHERE id = '{team}' FOR UPDATE") as session:
        await session.execute(
            delete(TeamMember).where(TeamMember.team_id == UUID(team), TeamMember.user_id == bob)
        )
        request = asyncio.ensure_future(ada.post(f"/api/lists/{todo}/cards", json={"title": "New"}))
        await waiting(app, [request])
    response = await request
    assert response.status_code == 201
    shown = await card_of(ada, response.json()["id"])
    assert shown["people_ids"] == []
    assert rule_lines(shown) == []
