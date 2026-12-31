"""Filters and search of a table: what each operator matches, and what a bad filter gets."""

import json
from datetime import UTC, date, datetime
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import event
from test_tables_books import column_named, make_book, ok
from test_tables_rows import JSON, add_rows, new_column, new_table
from test_teams import Join, add, make_team, user_id

from app.config import Settings
from app.tables.filters import window

# Three rows, named r1, r2 and r3, whose value in the column is the first of each list.


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


CASES: dict[str, tuple[dict[str, object], list[object], list[tuple[str, object, list[str]]]]] = {
    "text": (
        {},
        ["Apple", "banana", None],
        [
            ("is", "apple", ["r1"]),
            ("is_not", "apple", ["r2", "r3"]),
            ("contains", "AN", ["r2"]),
            ("not_contains", "an", ["r1", "r3"]),
            ("starts", "APP", ["r1"]),
            ("ends", "ana", ["r2"]),
            ("empty", None, ["r3"]),
            ("not_empty", None, ["r1", "r2"]),
            ("contains", "%", []),
            ("contains", "_", []),
        ],
    ),
    "long_text": (
        {},
        ["Apple pie", "banana", None],
        [("contains", "pie", ["r1"]), ("empty", None, ["r3"])],
    ),
    "url": (
        {},
        ["https://a.example", "http://b.example", None],
        [("contains", "B.EX", ["r2"]), ("starts", "https", ["r1"]), ("empty", None, ["r3"])],
    ),
    "email": (
        {},
        ["a@example.com", "b@example.org", None],
        [("ends", ".org", ["r2"]), ("not_contains", "org", ["r1", "r3"])],
    ),
    "phone": (
        {},
        ["+44 20 7946 0958", "020 7946 0000", None],
        [
            ("starts", "+", ["r1"]),
            ("contains", "7946", ["r1", "r2"]),
            ("is_not", "+", ["r1", "r2", "r3"]),
        ],
    ),
    "number": (
        {"decimals": 2},
        ["12.5", "3", None],
        [
            ("=", "12.5", ["r1"]),
            ("!=", "12.5", ["r2", "r3"]),
            ("<", "10", ["r2"]),
            ("<=", "12.5", ["r1", "r2"]),
            (">", "3", ["r1"]),
            (">=", "3", ["r1", "r2"]),
            ("empty", None, ["r3"]),
            ("not_empty", None, ["r1", "r2"]),
        ],
    ),
    "rating": (
        {},
        [4, 2, None],
        [("=", 4, ["r1"]), (">", 2, ["r1"]), ("!=", 4, ["r2", "r3"]), ("empty", None, ["r3"])],
    ),
    "checkbox": ({}, [True, False, None], [("is", True, ["r1"]), ("is", False, ["r2", "r3"])]),
    "date": (
        {},
        ["2026-12-30", "2026-12-31", None],
        [
            ("is", "2026-12-31", ["r2"]),
            ("before", "2026-12-31", ["r1"]),
            ("after", "2026-12-30", ["r2"]),
            ("on_or_before", "2026-12-31", ["r1", "r2"]),
            ("on_or_after", "2026-12-31", ["r2"]),
            ("within", "tomorrow", []),
            ("empty", None, ["r3"]),
            ("not_empty", None, ["r1", "r2"]),
        ],
    ),
    "choice": (
        {},
        ["@red", "@blue", None],
        [
            ("any_of", ["@red"], ["r1"]),
            ("none_of", ["@red"], ["r2", "r3"]),
            ("any_of", ["@blue", "@red"], ["r1", "r2"]),
            ("empty", None, ["r3"]),
            ("not_empty", None, ["r1", "r2"]),
        ],
    ),
    "choices": (
        {},
        [["@red", "@blue"], ["@blue"], None],
        [
            ("any_of", ["@red"], ["r1"]),
            ("all_of", ["@red", "@blue"], ["r1"]),
            ("all_of", ["@blue"], ["r1", "r2"]),
            ("none_of", ["@red"], ["r2", "r3"]),
            ("empty", None, ["r3"]),
            ("not_empty", None, ["r1", "r2"]),
        ],
    ),
    "person": (
        {},
        ["@ada", "@bob", None],
        [
            ("any_of", ["@ada"], ["r1"]),
            ("none_of", ["@ada"], ["r2", "r3"]),
            ("empty", None, ["r3"]),
        ],
    ),
    "created_by": (
        {},
        [None, None, None],
        [("any_of", ["@ada"], ["r1", "r2", "r3"]), ("none_of", ["@ada"], [])],
    ),
    "link": (
        {},
        [["@x1", "@x2"], ["@x2"], None],
        [
            ("any_of", ["@x1"], ["r1"]),
            ("none_of", ["@x1"], ["r2", "r3"]),
            ("all_of", ["@x1", "@x2"], ["r1"]),
            ("all_of", ["@x2"], ["r1", "r2"]),
            ("empty", None, ["r3"]),
            ("not_empty", None, ["r1", "r2"]),
        ],
    ),
    "created_at": (
        {},
        [None, None, None],
        [("after", "2000-01-01", ["r1", "r2", "r3"]), ("before", "2000-01-01", [])],
    ),
    "updated_at": (
        {},
        [None, None, None],
        [("after", "2000-01-01", ["r1", "r2", "r3"]), ("is", "2000-01-01", [])],
    ),
}


def token_values(value: object, env: dict[str, object]) -> object:
    """Replaces "@name" strings by the ids the test made, anywhere in a value."""
    if isinstance(value, str) and value.startswith("@"):
        return env[value[1:]]
    if isinstance(value, list):
        return [token_values(item, env) for item in value]
    return value


async def column_for(
    ada: AsyncClient, app: FastAPI, book: str, table: str, kind: str, options: dict[str, object]
) -> tuple[str, dict[str, object]]:
    """Makes the column of a kind, with what its values refer to, as the environment."""
    env: dict[str, object] = {
        "ada": str(await user_id(app, "ada")),
        "bob": str(await user_id(app, "bob")),
    }
    if kind == "link":
        other = await new_table(ada, book, "Other")
        names = {"id": await column_named(app, other, "Name")}
        for name in ("x1", "x2"):
            made = await add_rows(ada, other, [{"cells": {names["id"]: name}}])
            env[name] = made.json()[0]["id"]
        column = await new_column(ada, table, "Value", "link", {"table": other})
        return column["id"], env
    if kind in ("choice", "choices"):
        column = await new_column(
            ada,
            table,
            "Value",
            kind,
            {"choices": [{"name": "Red", "colour": "red"}, {"name": "Blue", "colour": "blue"}]},
        )
        red, blue = column["options"]["choices"]
        env.update(red=red["id"], blue=blue["id"])
        return column["id"], env
    column = await new_column(ada, table, "Value", kind, options)
    return column["id"], env


async def made_table(app: FastAPI, join: Join) -> tuple[AsyncClient, str, str, str, str]:
    """Ada, a team with Bob in it, a book and a table with a name column. Returns that column."""
    ada = await join("ada")
    await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    book = await make_book(ada, team)
    table = await new_table(ada, book, "Items")
    name = await column_named(app, table, "Name")
    return ada, team, book, table, name


async def rows_named(
    ada: AsyncClient,
    table: str,
    name: str,
    value_column: str | None,
    values: list[object],
    env: dict[str, object],
) -> None:
    for number, value in enumerate(values, 1):
        cells: dict[str, object] = {name: f"r{number}"}
        if value_column is not None and value is not None:
            cells[value_column] = token_values(value, env)
        await add_rows(ada, table, [{"cells": cells}])


async def query_names(client: AsyncClient, table: str, name: str, **body: object) -> list[str]:
    response = await ok(client.post(f"/api/tables/{table}/query", json=body))
    return [row["cells"][name] for row in response.json()["rows"]]


@pytest.mark.parametrize(
    ("kind", "op", "value", "expected"),
    [
        (kind, op, value, expected)
        for kind, (_, _, cases) in CASES.items()
        for op, value, expected in cases
    ],
    ids=lambda item: str(item),
)
async def test_each_operator_matches_the_rows_it_names(
    app: FastAPI, join: Join, kind: str, op: str, value: object, expected: list[str]
) -> None:
    ada, _, book, table, name = await made_table(app, join)
    options, values, _ = CASES[kind]
    value_column, env = await column_for(ada, app, book, table, kind, dict(options))
    await rows_named(ada, table, name, value_column, values, env)
    filtered = {"column": value_column, "op": op, "value": token_values(value, env)}
    assert await query_names(ada, table, name, filter=filtered) == expected


async def test_the_date_is_read_in_the_zone_of_the_request(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await made_table(app, join)
    stamp = (await new_column(ada, table, "Moment", "date", {"time": True}))["id"]
    await add_rows(ada, table, [{"cells": {name: "late", stamp: "2026-12-31T23:30:00+00:00"}}])
    await add_rows(ada, table, [{"cells": {name: "early", stamp: "2026-12-31T01:00:00+05:30"}}])
    later = {"column": stamp, "op": "on_or_after", "value": "2027-01-01"}
    assert await query_names(ada, table, name, filter=later, zone="Asia/Kolkata") == ["late"]
    assert await query_names(ada, table, name, filter=later, zone="UTC") == []
    assert await query_names(ada, table, name, filter=later, zone="America/New_York") == []


@pytest.mark.parametrize(
    ("period", "expected"),
    [
        ("today", ["r2"]),
        ("yesterday", ["r1"]),
        ("tomorrow", []),
        ("last_7_days", ["r1"]),
        ("next_7_days", []),
        ("last_30_days", ["r1"]),
        ("next_30_days", []),
    ],
)
async def test_within_matches_the_days_the_period_names(
    app: FastAPI, join: Join, period: str, expected: list[str]
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    day = (await new_column(ada, table, "Day", "date"))["id"]
    today = datetime.now(UTC).date()
    values = [date.fromordinal(today.toordinal() - 1).isoformat(), today.isoformat()]
    await add_rows(ada, table, [{"cells": {name: "r1", day: values[0]}}])
    await add_rows(ada, table, [{"cells": {name: "r2", day: values[1]}}])
    within = {"column": day, "op": "within", "value": period}
    assert await query_names(ada, table, name, filter=within, zone="UTC") == expected


@pytest.mark.parametrize(
    ("period", "start", "end"),
    [
        ("today", date(2026, 12, 31), date(2027, 1, 1)),
        ("yesterday", date(2026, 12, 30), date(2026, 12, 31)),
        ("tomorrow", date(2027, 1, 1), date(2027, 1, 2)),
        ("last_7_days", date(2026, 12, 24), date(2026, 12, 31)),
        ("next_7_days", date(2027, 1, 1), date(2027, 1, 8)),
        ("last_30_days", date(2026, 12, 1), date(2026, 12, 31)),
        ("next_30_days", date(2027, 1, 1), date(2027, 1, 31)),
        ("this_week", date(2026, 12, 28), date(2027, 1, 4)),
        ("this_month", date(2026, 12, 1), date(2027, 1, 1)),
        ("this_year", date(2026, 1, 1), date(2027, 1, 1)),
    ],
)
def test_each_period_is_a_range_of_days_from_today(period: str, start: date, end: date) -> None:
    assert window(period, date(2026, 12, 31)) == (start, end)


def test_this_month_and_week_in_other_months_start_on_their_own_days() -> None:
    assert window("this_month", date(2026, 2, 10)) == (date(2026, 2, 1), date(2026, 3, 1))
    assert window("this_week", date(2026, 3, 1)) == (date(2026, 2, 23), date(2026, 3, 2))


async def post_query(client: AsyncClient, table: str, body: object) -> Response:
    """Sends the body as escaped JSON, so that NUL and a lone surrogate can be sent too."""
    return await client.post(f"/api/tables/{table}/query", content=json.dumps(body), headers=JSON)


async def test_a_filter_is_checked_and_refused_for_each_fault(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    flag = (await new_column(ada, table, "Flag", "checkbox"))["id"]
    day = (await new_column(ada, table, "Day", "date"))["id"]
    pick = (await new_column(ada, table, "Pick", "choice", {"choices": []}))["id"]
    faults: list[tuple[object, str]] = [
        ({"column": flag, "op": "is", "value": "yes"}, "Pick true or false."),
        ({"column": day, "op": "within", "value": "someday"}, "Pick a period from the list."),
        (
            {"column": pick, "op": "any_of", "value": "red"},
            "Give a list of at most 200 ids to match.",
        ),
        ({"column": name, "op": "contains"}, "Give a value for the filter on Name."),
        ({"column": name, "op": "contains", "value": 5}, "Give some text to look for."),
        ({"column": name, "op": "contains", "value": ""}, "Give some text to look for."),
        ({"column": name, "op": "contains", "value": "x" * 1001}, "Use at most 1000 characters."),
        ({"column": name, "op": "contains", "value": "a\x00b"}, "Use ordinary characters."),
        ({"column": name, "op": "contains", "value": "\ud800"}, "Use ordinary characters."),
        (
            {"column": amount, "op": "contains", "value": "1"},
            "The Amount column does not take contains.",
        ),
        (
            {"column": amount, "op": "nearly", "value": "1"},
            "The Amount column does not take nearly.",
        ),
        ({"column": amount, "op": "=", "value": "abc"}, "Use a number, as text like 12.5."),
        ({"column": amount, "op": "=", "value": None}, "Give a value for the filter on Amount."),
        ({"column": str(UUID(int=1)), "op": "empty"}, "Pick a column of this table."),
        ({"op": "empty"}, "A filter is a group or a condition."),
        ({"all": "nope"}, "A filter is a group or a condition."),
        ({"all": [], "any": []}, "A filter is a group or a condition."),
        ({"column": name, "op": "empty", "extra": 1}, "A filter is a group or a condition."),
        ("empty", "A filter is a group or a condition."),
    ]
    for tree, detail in faults:
        response = await post_query(ada, table, {"filter": tree})
        assert (response.status_code, response.json()) == (422, {"detail": detail}), tree


async def test_a_filter_takes_groups_nested_five_deep_and_fifty_conditions(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    await add_rows(ada, table, [{"cells": {name: "r1"}}, {"cells": {name: "r2"}}])
    leaf = {"column": name, "op": "is", "value": "r1"}
    five = {"any": [{"all": [{"any": [{"all": [leaf]}]}]}]}
    assert await query_names(ada, table, name, filter=five) == ["r1"]
    six = {"all": [{"all": [{"all": [{"all": [{"all": [{"all": [leaf]}]}]}]}]}]}
    response = await post_query(ada, table, {"filter": six})
    assert (response.status_code, response.json()) == (
        422,
        {"detail": "Nest groups at most 5 deep."},
    )
    assert await query_names(ada, table, name, filter={"any": [leaf] * 50}) == ["r1"]
    response = await post_query(ada, table, {"filter": {"any": [leaf] * 51}})
    assert (response.status_code, response.json()) == (
        422,
        {"detail": "A filter holds at most 50 conditions."},
    )
    assert await query_names(ada, table, name, filter={"all": []}) == ["r1", "r2"]
    assert await query_names(ada, table, name, filter={"any": []}) == ["r1", "r2"]


async def test_a_bad_zone_is_refused(app: FastAPI, join: Join) -> None:
    ada, _, _, table, _ = await made_table(app, join)
    for zone in ("Nowhere/Land", "", "../etc"):
        response = await ada.post(f"/api/tables/{table}/query", json={"zone": zone})
        assert (response.status_code, response.json()) == (
            422,
            {"detail": "Use a time zone name like Europe/London."},
        ), zone


async def test_a_text_filter_matches_its_characters_only(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    await add_rows(
        ada, table, [{"cells": {name: 'it\'s "ok" 100%'}}, {"cells": {name: "back\\slash"}}]
    )
    quoted = {"column": name, "op": "contains", "value": '\'s "ok"'}
    assert await query_names(ada, table, name, filter=quoted) == ['it\'s "ok" 100%']
    slash = {"column": name, "op": "contains", "value": "\\"}
    assert await query_names(ada, table, name, filter=slash) == ["back\\slash"]
    percent = {"column": name, "op": "contains", "value": "100%"}
    assert await query_names(ada, table, name, filter=percent) == ['it\'s "ok" 100%']


async def test_search_finds_text_in_any_text_column(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    note = (await new_column(ada, table, "Note", "long_text"))["id"]
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    await add_rows(
        ada,
        table,
        [{"cells": {name: "Ana", note: "likes tea"}}, {"cells": {name: "Bo", amount: "5"}}],
    )
    assert await query_names(ada, table, name, search="TEA") == ["Ana"]
    assert await query_names(ada, table, name, search="a_") == []
    assert await query_names(ada, table, name, search="%") == []
    assert await query_names(ada, table, name, search="   ") == ["Ana", "Bo"]
    assert await query_names(ada, table, name, search="5") == ["Bo"]


async def test_a_search_over_a_table_with_no_text_number_or_choice_column_finds_nothing(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, _, _ = await made_table(app, join)
    checks = await new_table(ada, book, "Checks")
    done = (await new_column(ada, checks, "Done", "checkbox"))["id"]
    name = await column_named(app, checks, "Name")
    await ok(add_rows(ada, checks, [{"cells": {name: "x", done: True}}]))
    assert await query_names(ada, checks, name, search="true") == []


async def test_a_filter_on_ids_refuses_a_list_that_is_not_ids(app: FastAPI, join: Join) -> None:
    ada, _, book, table, _ = await made_table(app, join)
    owner = (await new_column(ada, table, "Owner", "person"))["id"]
    other = await new_table(ada, book, "Other")
    link = (await new_column(ada, table, "Links", "link", {"table": other}))["id"]
    too_many = [str(UUID(int=n)) for n in range(201)]
    for tree in (
        {"column": owner, "op": "any_of", "value": "not a list"},
        {"column": link, "op": "any_of", "value": ["not an id"]},
        {"column": link, "op": "any_of", "value": [1]},
        {"column": owner, "op": "any_of", "value": too_many},
    ):
        response = await post_query(ada, table, {"filter": tree})
        assert response.status_code == 422, tree


async def test_an_id_that_is_gone_matches_nothing_and_the_filter_still_runs(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await made_table(app, join)
    colours = [{"name": "Red", "colour": "red"}, {"name": "Blue", "colour": "blue"}]
    pick = await new_column(ada, table, "Pick", "choice", {"choices": colours})
    red, blue = (choice["id"] for choice in pick["options"]["choices"])
    await add_rows(ada, table, [{"cells": {name: "r1", pick["id"]: red}}])
    saved = {"column": pick["id"], "op": "any_of", "value": [red]}
    assert await query_names(ada, table, name, filter=saved) == ["r1"]
    await ok(
        ada.post(
            f"/api/columns/{pick['id']}",
            json={"options": {"choices": [{"id": blue, "name": "Blue", "colour": "blue"}]}},
        )
    )
    assert await query_names(ada, table, name, filter=saved) == []
    other = await new_table(ada, book, "Other")
    link = (await new_column(ada, table, "Links", "link", {"table": other}))["id"]
    row = (await add_rows(ada, table, [{"cells": {name: "r2", link: []}}])).json()[0]["id"]
    await ok(ada.post(f"/api/tables/{table}/rows/delete", json={"ids": [row]}))
    gone = {"column": link, "op": "any_of", "value": [row]}
    assert await query_names(ada, table, name, filter=gone) == []


async def test_an_id_list_costs_no_query_however_long_it_is(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    owner = (await new_column(ada, table, "Owner", "person"))["id"]
    await add_rows(ada, table, [{"cells": {name: "r1"}}])
    statements: list[str] = []
    engine = app.state.sessions.kw["bind"].sync_engine

    def seen(connection: object, cursor: object, statement: str, *rest: object) -> None:
        statements.append(statement)

    async def count(ids: list[str]) -> int:
        statements.clear()
        filtered = {"column": owner, "op": "any_of", "value": ids}
        await query_names(ada, table, name, filter=filtered)
        return len(statements)

    event.listen(engine, "before_cursor_execute", seen)
    try:
        one = await count([str(UUID(int=2))])
        many = await count([str(UUID(int=n)) for n in range(2, 202)])
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    assert one == many


async def test_search_finds_a_number_as_written_and_a_choice_by_its_name(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    colours = [{"name": "Red", "colour": "red"}, {"name": "Blue", "colour": "blue"}]
    pick = await new_column(ada, table, "Pick", "choice", {"choices": colours})
    many = await new_column(ada, table, "Many", "choices", {"choices": colours})
    red, blue = (choice["id"] for choice in pick["options"]["choices"])
    (_, many_blue) = (choice["id"] for choice in many["options"]["choices"])
    cells = [
        {name: "r1", amount: "12.5", pick["id"]: red, many["id"]: [many_blue]},
        {name: "r2", amount: "3", pick["id"]: blue},
    ]
    await ok(add_rows(ada, table, [{"cells": cell} for cell in cells]))
    assert await query_names(ada, table, name, search="12.5") == ["r1"]
    assert await query_names(ada, table, name, search="3") == ["r2"]
    assert await query_names(ada, table, name, search="RED") == ["r1"]
    assert await query_names(ada, table, name, search="blu") == ["r1", "r2"]
    assert await query_names(ada, table, name, search="green") == []


async def test_a_limit_of_one_to_two_hundred_rows_is_checked(app: FastAPI, join: Join) -> None:
    ada, _, _, table, _ = await made_table(app, join)
    for limit in (0, 201):
        assert (
            await ada.post(f"/api/tables/{table}/query", json={"limit": limit})
        ).status_code == 422
