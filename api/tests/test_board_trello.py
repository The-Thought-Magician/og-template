"""Importing a board from Trello's JSON export: what comes over, what is left out, the limits."""

import json
import time
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from test_boards import board_of, card_of, make_board, ok, refused
from test_teams import Join, add, make_team

from app.boards import trello
from app.config import Settings

NOT_JSON = "The file is not valid JSON."
NOT_TRELLO = "This file is not a board exported from Trello."
TOO_LARGE = "The file is larger than 20 MB."
NOT_MEMBER = "Your role in this team does not allow that."


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.boards_enabled = True
    return settings


def export() -> dict[str, Any]:
    """A small board the way Trello exports it: only the fields we read are filled in."""
    return {
        "name": "Export",
        "closed": False,
        "lists": [
            {"id": "L1", "name": "To do", "closed": False, "pos": 1},
            {"id": "L2", "name": "Done", "closed": False, "pos": 2},
            {"id": "L3", "name": "Old", "closed": True, "pos": 3},
        ],
        "labels": [
            {"id": "B1", "name": "Bug", "color": "red"},
            {"id": "B2", "name": "", "color": "green"},
        ],
        "cards": [
            {
                "id": "C1",
                "name": "Fence",
                "desc": "Two rails",
                "idList": "L1",
                "idLabels": ["B1"],
                "pos": 1,
                "due": "2030-01-02T10:00:00.000Z",
                "dueComplete": True,
                "closed": False,
                "attachments": [
                    {"name": "Spec", "url": "https://example.com/spec"},
                    {"name": "Bad", "url": "javascript:alert(1)"},
                ],
            },
            {"id": "C2", "name": "Gate", "desc": "", "idList": "L2", "pos": 2, "closed": True},
        ],
        "checklists": [
            {
                "id": "K1",
                "name": "Steps",
                "idCard": "C1",
                "checkItems": [
                    {"id": "I1", "name": "Buy rails", "state": "complete", "pos": 1},
                    {"id": "I2", "name": "Dig", "state": "incomplete", "pos": 2},
                ],
            }
        ],
        "actions": [
            {
                "id": "A1",
                "type": "commentCard",
                "date": "2026-03-01T09:00:00.000Z",
                "data": {"text": "Looks good", "card": {"id": "C1"}},
                "memberCreator": {"fullName": "Sam Lee", "username": "sam"},
            }
        ],
    }


async def send(client: AsyncClient, team: str, body: object) -> Response:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return await client.post(
        f"/api/teams/{team}/import/trello",
        content=raw,
        headers={"Content-Type": "application/json"},
    )


async def come_in(client: AsyncClient, team: str, body: object) -> dict[str, Any]:
    return (await ok(send(client, team, body))).json()


async def titles(client: AsyncClient, board: str) -> list[str]:
    return [row["title"] for row in (await board_of(client, board))["cards"]]


async def test_a_trello_board_comes_over_with_lists_labels_cards_and_checklists(
    join: Join,
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    made = await come_in(ada, team, export())
    board = made["board"]["id"]
    assert made["board"] == {"id": board, "title": "Export", "colour": "blue", "archived": False}
    assert made["counts"] == {"lists": 3, "cards": 2, "comments": 1, "links": 1}
    assert made["left_out"] == {"not_web": 1}
    shown = await board_of(ada, board)
    assert [row["title"] for row in shown["lists"]] == ["To do", "Done"]
    assert [row["name"] for row in shown["labels"]] == ["Bug", "green"]
    assert [card["title"] for card in shown["cards"]] == ["Fence"]
    fence = shown["cards"][0]
    assert fence["due_at"] is not None
    assert (fence["due_done"], fence["checklist"]) == (True, {"done": 1, "total": 2})
    assert len(fence["label_ids"]) == 1
    card = await card_of(ada, fence["id"])
    assert card["description"] == "Two rails"
    assert [link["name"] for link in card["links"]] == ["Spec"]
    assert [(row["name"], row["text"]) for row in card["comments"]] == [("Sam Lee", "Looks good")]
    items = card["checklists"][0]["items"]
    assert [(item["text"], item["done"]) for item in items] == [("Buy rails", True), ("Dig", False)]
    archived = (await ok(ada.get(f"/api/boards/{board}/archive"))).json()
    assert sorted((row["kind"], row["title"]) for row in archived) == [
        ("card", "Gate"),
        ("list", "Old"),
    ]


async def test_a_hostile_file_is_read_by_hand_and_what_cannot_be_read_is_left_out(
    join: Join,
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    payload = export()
    payload["name"] = 5
    payload["lists"].append({"id": "L1", "name": "Again"})
    payload["lists"].append("junk")
    payload["lists"].append({"name": "No id"})
    payload["lists"].append({"id": "L9", "name": "Top", "pos": "top"})
    payload["lists"].append({"id": "L8"})
    payload["cards"] += [
        {"id": "C3", "name": "No list", "idList": "nowhere"},
        {"id": "C7", "name": "Number", "idList": 5},
        {
            "id": "C4",
            "name": "A\x00B\ud800C",
            "idList": "L1",
            "pos": 5,
            "due": "9999-01-01T00:00:00Z",
        },
        {
            "id": "C5",
            "name": "x" * 300,
            "desc": "y" * 20_001,
            "idList": "L1",
            "pos": 9,
            "due": "2026-02-30T00:00:00Z",
        },
        {
            "id": "C6",
            "name": "Naive",
            "idList": "L1",
            "due": "2026-01-01T00:00:00",
            "idLabels": ["B1", "B1", "nope", 5],
        },
        {"id": "C8", "idList": "L1", "pos": True},
        {"id": "C9", "name": "Huge", "idList": "L1", "pos": 10**400},
        {"id": "C10", "name": "Nan", "idList": "L1", "pos": float("nan")},
        {
            "id": "C11",
            "name": "Long date",
            "idList": "L1",
            "due": "2026-01-01T00:00:00.000000000000000000000000000000Z",
        },
    ]
    made = await come_in(ada, team, payload)
    assert made["left_out"] == {
        "unreadable": 2,
        "repeated": 1,
        "dangling": 2,
        "cut": 2,
        "due": 4,
        "not_web": 1,
    }
    assert made["counts"]["lists"] == 5
    assert made["counts"]["cards"] == 9
    board = made["board"]["id"]
    assert made["board"]["title"] == "Imported from Trello"
    shown = await board_of(ada, board)
    assert [row["title"] for row in shown["lists"]] == ["To do", "Done", "Top", "Untitled list"]
    assert await titles(ada, board) == [
        "Fence",
        "ABC",
        "x" * 200,
        "Naive",
        "Untitled card",
        "Huge",
        "Nan",
        "Long date",
    ]
    naive = shown["cards"][3]
    assert len(naive["label_ids"]) == 1


async def test_labels_without_a_name_take_their_colour_and_odd_colours_become_grey(
    join: Join,
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    payload = export()
    payload["labels"] += [
        {"id": "B3", "name": None, "color": "sky"},
        {"id": "B4", "color": "mauve"},
        {"id": "B5", "name": "", "color": None},
    ]
    made = await come_in(ada, team, payload)
    assert made["left_out"] == {"unreadable": 1, "not_web": 1}
    shown = await board_of(ada, made["board"]["id"])
    assert [(row["name"], row["colour"]) for row in shown["labels"]] == [
        ("Bug", "red"),
        ("green", "green"),
        ("sky", "blue"),
        ("mauve", "grey"),
    ]


async def test_only_web_addresses_become_links(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    payload = export()
    payload["cards"][0]["attachments"] = [
        {"name": "Good", "url": "https://a.example/x"},
        {"name": "Plain", "url": "HTTP://b.example"},
        {"url": "http://"},
        {"name": "Bad", "url": "ftp://c.example"},
        "junk",
        {"name": "Long", "url": "https://d.example/" + "a" * 2000},
        {"name": "Control", "url": "https://e.example/\u0001"},
        {"name": "   ", "url": "https://f.example"},
        {"name": "Number", "url": 5},
        {"name": "Broken", "url": "https://[::1"},
    ]
    made = await come_in(ada, team, payload)
    assert made["counts"]["links"] == 3
    assert made["left_out"] == {"unreadable": 1, "not_web": 6}
    card = await card_of(ada, (await board_of(ada, made["board"]["id"]))["cards"][0]["id"])
    assert [link["name"] for link in card["links"]] == ["Good", "Plain", "https://f.example"]


async def test_links_past_fifty_on_a_card_are_left_out(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    payload = export()
    payload["cards"][0]["attachments"] = [
        {"name": f"Link {number}", "url": f"https://a.example/{number}"} for number in range(52)
    ]
    made = await come_in(ada, team, payload)
    assert (made["counts"]["links"], made["left_out"]) == (50, {"extra_links": 2})


async def test_comments_keep_their_writer_and_skip_what_has_no_card(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    payload = export()
    payload["actions"] += [
        {
            "type": "commentCard",
            "date": "2026-03-02T09:00:00Z",
            "data": {"text": "No name", "card": {"id": "C1"}},
        },
        {"type": "commentCard", "data": {"text": "Nowhere", "card": {"id": "ZZ"}}},
        {"type": "commentCard", "data": {"text": "   ", "card": {"id": "C1"}}},
        {"type": "commentCard", "data": "text"},
        {"type": "commentCard", "data": {"text": "Orphan"}},
        {"type": "updateCard", "data": {}},
        {
            "type": "commentCard",
            "date": "not a date",
            "data": {"text": "Undated", "card": {"id": "C1"}},
            "memberCreator": {"username": "kim"},
        },
    ]
    made = await come_in(ada, team, payload)
    assert made["counts"]["comments"] == 3
    assert made["left_out"] == {"dangling": 2, "unreadable": 2, "not_web": 1}
    card = await card_of(ada, (await board_of(ada, made["board"]["id"]))["cards"][0]["id"])
    assert [(row["name"], row["text"]) for row in card["comments"]] == [
        ("Sam Lee", "Looks good"),
        ("Trello member", "No name"),
        ("kim", "Undated"),
    ]


async def test_checklists_past_their_limits_are_left_out(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    payload = export()
    payload["checklists"] = [
        {"id": f"K{number}", "name": "", "idCard": "C1", "checkItems": []} for number in range(21)
    ]
    payload["checklists"][0]["checkItems"] = [
        {"id": f"I{number}", "name": "Step", "state": "complete", "pos": number}
        for number in range(101)
    ]
    payload["checklists"].append({"id": "K99", "name": "Lost", "idCard": "nowhere"})
    made = await come_in(ada, team, payload)
    assert made["left_out"] == {
        "extra_checklists": 1,
        "extra_items": 1,
        "dangling": 1,
        "not_web": 1,
    }
    card = await card_of(ada, (await board_of(ada, made["board"]["id"]))["cards"][0]["id"])
    assert len(card["checklists"]) == 20
    assert card["checklists"][0]["title"] == "Checklist"
    assert len(card["checklists"][0]["items"]) == 100
    assert card["checklists"][0]["items"][0]["done"] is True


async def test_a_file_that_is_not_a_trello_export_is_refused(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    await refused(send(ada, team, b"not json"), 422, NOT_JSON)
    await refused(send(ada, team, b""), 422, NOT_JSON)
    await refused(send(ada, team, b"[]"), 422, NOT_TRELLO)
    await refused(send(ada, team, {"name": "x"}), 422, NOT_TRELLO)
    await refused(send(ada, team, {"lists": {}, "cards": []}), 422, NOT_TRELLO)
    await refused(send(ada, team, {"lists": [], "cards": 5}), 422, NOT_TRELLO)


async def test_a_file_nested_too_deep_is_refused_and_a_shallow_one_is_read(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    head = b'{"lists": [], "cards": [], "extra": '
    tail = b"}"
    # Python's limit differs by version; no stack holds this many levels.
    levels = 5_000_000
    deep = head + b"[" * levels + b"]" * levels + tail
    await refused(send(ada, team, deep), 422, NOT_JSON)
    # A shallow file parses, and its unknown field is simply not read.
    shallow = head + b"[" * 1000 + b"]" * 1000 + tail
    assert (await ok(send(ada, team, shallow))).status_code == 201


async def test_a_file_over_twenty_megabytes_is_refused_before_it_is_read(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    assert trello.MAX_FILE_BYTES == 20 * 1024 * 1024
    # Spaces are valid JSON, so only the size can refuse this file.
    await refused(send(ada, team, b" " * (trello.MAX_FILE_BYTES + 1)), 413, TOO_LARGE)


async def test_over_the_limits_nothing_is_made(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    lists = [{"id": f"L{number}", "name": "x"} for number in range(101)]
    labels = [{"id": f"B{number}", "name": "x", "color": "red"} for number in range(51)]
    cards = [{"id": f"C{number}", "name": "x", "idList": "L1"} for number in range(5001)]
    payload = export()
    payload["lists"] = lists
    await refused(send(ada, team, payload), 422, "A board holds 100 lists. This file has 101.")
    payload = export()
    payload["labels"] = labels
    await refused(send(ada, team, payload), 422, "A board holds 50 labels. This file has 51.")
    payload = export()
    payload["cards"] = cards
    await refused(send(ada, team, payload), 422, "A board holds 5000 cards. This file has 5001.")
    assert (await ok(ada.get(f"/api/teams/{team}/boards"))).json() == []


async def test_a_free_team_counts_the_import_as_a_board(settings: Settings, join: Join) -> None:
    settings.free_team_boards = 1
    ada = await join("ada")
    team = await make_team(ada)
    await make_board(ada, team)
    limit = "A free team holds 1 boards. Upgrade to Pro, or archive a board."
    await refused(send(ada, team, export()), 409, limit)


async def test_only_members_import(app: FastAPI, client: AsyncClient, join: Join) -> None:
    ada, viewer, outsider = await join("ada"), await join("vee"), await join("out")
    team = await make_team(ada)
    await add(app, team, "vee", "viewer")
    await refused(send(viewer, team, export()), 403, NOT_MEMBER)
    await refused(send(outsider, team, export()), 404, "That team does not exist.")
    assert (await send(client, team, export())).status_code == 401


async def test_five_thousand_cards_come_over_in_seconds(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    payload = export()
    payload["cards"] = [
        {"id": f"C{number}", "name": f"Card {number}", "idList": "L1", "pos": number}
        for number in range(5000)
    ]
    payload["actions"] = []
    started = time.perf_counter()
    made = await come_in(ada, team, payload)
    seconds = time.perf_counter() - started
    assert made["counts"]["cards"] == 5000
    assert seconds < 10, f"{seconds:.1f} seconds"
