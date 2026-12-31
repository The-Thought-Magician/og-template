"""Each column kind: what is accepted and refused, what is stored, and how it reads back in SQL."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from test_tables_books import ok, setup
from test_teams import Join, add, user_id

from app.config import Settings
from app.models import TableColumn, TableRow
from app.tables import kinds, reads


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


async def new_column(
    client: AsyncClient, table: str, title: str, kind: str, options: dict[str, Any] | None = None
) -> dict[str, Any]:
    body = {"title": title, "kind": kind, "options": options or {}}
    return (await ok(client.post(f"/api/tables/{table}/columns", json=body))).json()


async def check(app: FastAPI, team: str, column: str, value: object) -> object:
    async with app.state.sessions() as session:
        loaded = await session.get(TableColumn, UUID(column))
        assert loaded is not None
        return await kinds.check(kinds.Scope(session, UUID(team)), loaded, value)


async def convert(
    app: FastAPI, team: str, old: str, kind: str, options: dict[str, Any], value: object
) -> tuple[object, bool]:
    async with app.state.sessions() as session:
        before = await session.get(TableColumn, UUID(old))
        assert before is not None
        after = TableColumn(
            id=before.id,
            table_id=before.table_id,
            title=before.title,
            kind=kind,
            options=options,
            position=before.position,
        )
        return await kinds.convert(
            kinds.Scope(session, UUID(team)), before, after, value, ZoneInfo("UTC")
        )


async def rows_in(app: FastAPI, table: str, count: int) -> list[UUID]:
    async with app.state.sessions.begin() as session:
        rows = [TableRow(table_id=UUID(table), position=n, cells={}) for n in range(1, count + 1)]
        session.add_all(rows)
        await session.flush()
        return [row.id for row in rows]


async def read_back(app: FastAPI, column: str, row: UUID) -> object:
    async with app.state.sessions() as session:
        loaded = await session.get(TableColumn, UUID(column))
        assert loaded is not None
        context = reads.Context({}, "UTC", date(2026, 1, 1), datetime(2026, 1, 1, tzinfo=UTC))
        query = select(reads.read(loaded, TableRow, context)).where(TableRow.id == row)
        return await session.scalar(query)


async def refused(app: FastAPI, team: str, column: str, value: object) -> None:
    with pytest.raises(ValueError):
        await check(app, team, column, value)


@pytest.mark.parametrize(
    ("value", "stored"), [("  hi  ", "hi"), ("", None), ("   ", None), (None, None)]
)
async def test_text_is_stored_trimmed_and_empty_is_absent(
    app: FastAPI, join: Join, value: object, stored: object
) -> None:
    ada, team, _, table = await setup(join, app)
    column = (await new_column(ada, table, "Words", "text"))["id"]
    assert await check(app, team, column, value) == stored


@pytest.mark.parametrize("value", ["a\nb", "x" * 1001, "a\x00b", "\ud800", 5])
async def test_text_refuses_lines_length_nul_surrogates_and_other_types(
    app: FastAPI, join: Join, value: object
) -> None:
    ada, team, _, table = await setup(join, app)
    column = (await new_column(ada, table, "Words", "text"))["id"]
    await refused(app, team, column, value)


async def test_long_text_keeps_lines_and_refuses_twenty_thousand_and_one(
    app: FastAPI, join: Join
) -> None:
    ada, team, _, table = await setup(join, app)
    column = (await new_column(ada, table, "Long", "long_text"))["id"]
    assert await check(app, team, column, "a\nb") == "a\nb"
    assert await check(app, team, column, "x" * 20_000) == "x" * 20_000
    await refused(app, team, column, "x" * 20_001)
    await refused(app, team, column, "a\x00b")


@pytest.mark.parametrize(
    ("kind", "good", "bad"),
    [
        ("url", "https://example.com/a?b=c", ["ftp://example.com", "https://", "x" * 2001]),
        ("email", "name@example.com", ["nope", "a@b", "a b@c.de"]),
        ("phone", "+1 (555) 123-4567", ["12", "letters here", "1" * 40]),
    ],
)
async def test_web_email_and_phone_values_are_checked_by_their_shape(
    app: FastAPI, join: Join, kind: str, good: str, bad: list[str]
) -> None:
    ada, team, _, table = await setup(join, app)
    column = (await new_column(ada, table, "Field", kind))["id"]
    assert await check(app, team, column, good) == good
    assert await check(app, team, column, None) is None
    for value in bad:
        await refused(app, team, column, value)


@pytest.mark.parametrize(
    ("value", "stored"),
    [
        ("12.50", "12.5"),
        ("-0", "0"),
        ("1e3", "1000"),
        (100, "100"),
        ("0.000001", "0.000001"),
        ("123456789012345", "123456789012345"),
        ("0E-999999999", "0"),
        (None, None),
    ],
)
async def test_numbers_are_stored_as_exact_text(
    app: FastAPI, join: Join, value: object, stored: object
) -> None:
    ada, team, _, table = await setup(join, app)
    column = (await new_column(ada, table, "Amount", "number", {"decimals": 2, "sign": "$"}))["id"]
    assert await check(app, team, column, value) == stored


@pytest.mark.parametrize(
    "value",
    [
        0.5,
        True,
        "abc",
        "NaN",
        "Infinity",
        "1234567890123456",
        "0.1234567",
        "1E+999999999",
        "1e-999999999",
        "9" * 5000,
    ],
)
async def test_numbers_refuse_floats_words_and_too_many_digits(
    app: FastAPI, join: Join, value: object
) -> None:
    ada, team, _, table = await setup(join, app)
    column = (await new_column(ada, table, "Amount", "number"))["id"]
    await refused(app, team, column, value)


async def test_a_huge_number_is_refused_with_the_usual_sentence(app: FastAPI, join: Join) -> None:
    ada, team, _, table = await setup(join, app)
    column = (await new_column(ada, table, "Amount", "number"))["id"]
    sentence = "Use at most 15 digits before the point and 6 after it."
    for value in ["1E+999999999", "1e-999999999", 10**5000, "1E-7"]:
        with pytest.raises(ValueError, match=sentence):
            await check(app, team, column, value)


async def test_checkbox_is_true_or_absent(app: FastAPI, join: Join) -> None:
    ada, team, _, table = await setup(join, app)
    column = (await new_column(ada, table, "Done", "checkbox"))["id"]
    assert await check(app, team, column, True) is True
    assert await check(app, team, column, False) is None
    assert await check(app, team, column, None) is None
    await refused(app, team, column, "yes")


async def test_a_date_is_stored_as_a_day_or_as_utc_with_its_time(app: FastAPI, join: Join) -> None:
    ada, team, _, table = await setup(join, app)
    day = (await new_column(ada, table, "Day", "date"))["id"]
    moment = (await new_column(ada, table, "When", "date", {"time": True}))["id"]
    assert await check(app, team, day, "2026-12-31") == "2026-12-31"
    assert await check(app, team, day, None) is None
    assert await check(app, team, moment, "2026-12-31T10:30:00+05:30") == (
        "2026-12-31T05:00:00+00:00"
    )
    for bad in ("2026-13-01", "1969-12-31", "2026-12-31T10:00", 20261231):
        await refused(app, team, day, bad)
    await refused(app, team, moment, "2026-12-31T10:30:00")
    await refused(app, team, moment, "not a time")


async def test_a_choice_must_be_one_of_its_choices(app: FastAPI, join: Join) -> None:
    ada, team, _, table = await setup(join, app)
    options = {"choices": [{"name": "Red", "colour": "red"}]}
    column = await new_column(ada, table, "Pick", "choice", options)
    red = column["options"]["choices"][0]["id"]
    assert await check(app, team, column["id"], red) == red
    assert await check(app, team, column["id"], None) is None
    await refused(app, team, column["id"], str(UUID(int=1)))
    await refused(app, team, column["id"], ["x"])


async def test_choices_are_a_list_of_their_choices_each_once(app: FastAPI, join: Join) -> None:
    ada, team, _, table = await setup(join, app)
    options = {"choices": [{"name": "Red", "colour": "red"}, {"name": "Blue", "colour": "blue"}]}
    column = await new_column(ada, table, "Pick", "choices", options)
    red, blue = (c["id"] for c in column["options"]["choices"])
    assert await check(app, team, column["id"], [red, blue]) == [red, blue]
    assert await check(app, team, column["id"], []) is None
    assert await check(app, team, column["id"], None) is None
    await refused(app, team, column["id"], [red, red])
    await refused(app, team, column["id"], [str(UUID(int=1))])
    await refused(app, team, column["id"], red)


async def test_a_person_must_be_a_member_of_the_team(app: FastAPI, join: Join) -> None:
    ada, team, _, table = await setup(join, app)
    await join("bob")
    await add(app, team, "bob", "member")
    await join("outsider")
    column = (await new_column(ada, table, "Who", "person"))["id"]
    bob_id = str(await user_id(app, "bob"))
    assert await check(app, team, column, bob_id) == bob_id
    assert await check(app, team, column, None) is None
    stranger = str(await user_id(app, "outsider"))
    await refused(app, team, column, stranger)
    await refused(app, team, column, "not an id")
    await refused(app, team, column, 4)


async def test_a_rating_is_a_whole_number_from_one_to_five(app: FastAPI, join: Join) -> None:
    ada, team, _, table = await setup(join, app)
    column = (await new_column(ada, table, "Stars", "rating"))["id"]
    assert await check(app, team, column, 4) == 4
    assert await check(app, team, column, "5") == 5
    assert await check(app, team, column, None) is None
    for bad in (0, 6, True, "x", "٣"):
        await refused(app, team, column, bad)


async def test_file_and_worked_out_cells_are_never_set_by_a_value(app: FastAPI, join: Join) -> None:
    ada, team, _, table = await setup(join, app)
    files = TableColumn(id=uuid4(), table_id=UUID(table), title="Docs", kind="file", options={})
    async with app.state.sessions() as session:
        assert await kinds.check(kinds.Scope(session, UUID(team)), files, None) is None
        with pytest.raises(ValueError, match="file routes"):
            await kinds.check(kinds.Scope(session, UUID(team)), files, "x")
    for kind in ("created_at", "updated_at", "created_by"):
        column = (await new_column(ada, table, kind.title(), kind))["id"]
        assert await check(app, team, column, None) is None
        await refused(app, team, column, "2026-01-01")


async def test_a_link_takes_rows_of_its_table_each_once(app: FastAPI, join: Join) -> None:
    ada, team, book, table = await setup(join, app)
    clients = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Clients"}))).json()
    link = await new_column(ada, table, "Client", "link", {"table": clients["id"]})
    client_rows = await rows_in(app, clients["id"], 2)
    assert await check(app, team, link["id"], None) == kinds.LinkEdit([])
    replaced = await check(app, team, link["id"], [str(client_rows[0])])
    assert replaced == kinds.LinkEdit([str(client_rows[0])])
    added = await check(app, team, link["id"], {"add": [str(client_rows[0])], "remove": []})
    assert added == kinds.LinkEdit(None, [str(client_rows[0])], [])
    await refused(app, team, link["id"], [str(client_rows[0])] * 2)
    await refused(app, team, link["id"], [str(UUID(int=1))])
    await refused(app, team, link["id"], "not a list")
    await refused(app, team, link["id"], ["nope"])
    await refused(app, team, link["id"], [str(i) for i in range(101)])
    await refused(app, team, link["id"], {"other": []})
    await refused(
        app, team, link["id"], {"add": [str(client_rows[0])], "remove": [str(client_rows[0])]}
    )
    await refused(
        app,
        team,
        link["id"],
        {
            "add": [str(UUID(int=i)) for i in range(60)],
            "remove": [str(UUID(int=i)) for i in range(60, 101)],
        },
    )


async def test_settled_options_keep_known_choice_ids_and_make_new_ones() -> None:
    known = str(UUID(int=7))
    current = {"choices": [{"id": known, "name": "A", "colour": "red"}]}
    raw = {"choices": [{"id": known, "name": "A", "colour": "red"}]}
    assert kinds.settle("choice", raw, current)["choices"][0]["id"] == known
    made = kinds.settle("choice", {"choices": [{"name": "B", "colour": "blue"}]}, current)
    assert made["choices"][0]["id"] != known
    assert kinds.settle("number", {}) == {"decimals": 0, "sign": ""}
    assert kinds.settle("date", {}) == {"time": False}
    assert kinds.settle("text", {}) == {}
    with pytest.raises(ValueError, match="Extra inputs"):
        kinds.settle("text", {"x": 1})
    twice = {"name": "A", "colour": "red", "id": str(UUID(int=5))}
    with pytest.raises(ValueError, match="once"):
        kinds.settle("choice", {"choices": [twice, twice]})


@pytest.mark.parametrize(
    ("kind", "options", "value", "expected"),
    [
        ("text", {}, "hi", "hi"),
        ("long_text", {}, "a\nb", "a\nb"),
        ("number", {"decimals": 2}, "12.50", Decimal("12.5")),
        ("checkbox", {}, True, True),
        ("date", {}, "2026-12-31", date(2026, 12, 31)),
        (
            "date",
            {"time": True},
            "2026-12-31T10:30:00+05:30",
            datetime(2026, 12, 31, 5, tzinfo=UTC),
        ),
        ("rating", {}, 4, 4),
        ("url", {}, "https://example.com", "https://example.com"),
    ],
)
async def test_a_stored_value_reads_back_in_sql_as_its_kind(
    app: FastAPI, join: Join, kind: str, options: dict[str, Any], value: object, expected: object
) -> None:
    ada, team, _, table = await setup(join, app)
    column = (await new_column(ada, table, "Probe", kind, options))["id"]
    stored = await check(app, team, column, value)
    async with app.state.sessions.begin() as session:
        probe = TableRow(table_id=UUID(table), position=1, cells={column: stored})
        session.add(probe)
        await session.flush()
        row = probe.id
    assert await read_back(app, column, row) == expected


async def test_choices_and_person_read_back_as_lists_and_ids(app: FastAPI, join: Join) -> None:
    ada, team, _, table = await setup(join, app)
    await join("bob")
    await add(app, team, "bob", "member")
    bob_id = str(await user_id(app, "bob"))
    options = {"choices": [{"name": "Red", "colour": "red"}, {"name": "Blue", "colour": "blue"}]}
    pick = await new_column(ada, table, "Pick", "choices", options)
    who = (await new_column(ada, table, "Who", "person"))["id"]
    red, blue = (c["id"] for c in pick["options"]["choices"])
    cells = {pick["id"]: [red, blue], who: await check(app, team, who, bob_id)}
    async with app.state.sessions.begin() as session:
        probe = TableRow(table_id=UUID(table), position=1, cells=cells)
        session.add(probe)
        await session.flush()
        row = probe.id
    assert await read_back(app, pick["id"], row) == [red, blue]
    assert await read_back(app, who, row) == UUID(bob_id)


async def test_worked_out_kinds_read_from_the_row(app: FastAPI, join: Join) -> None:
    ada, _, _, table = await setup(join, app)
    made = (await new_column(ada, table, "Made", "created_at"))["id"]
    by = (await new_column(ada, table, "By", "created_by"))["id"]
    rows = await rows_in(app, table, 1)
    assert await read_back(app, made, rows[0]) is not None
    assert await read_back(app, by, rows[0]) is None


async def test_links_are_held_once_and_both_sides_read_them(app: FastAPI, join: Join) -> None:
    ada, team, book, table = await setup(join, app)
    clients = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Clients"}))).json()
    link = await new_column(ada, table, "Client", "link", {"table": clients["id"]})
    partner = link["options"]["partner"]
    here = await rows_in(app, table, 2)
    there = await rows_in(app, clients["id"], 3)
    async with app.state.sessions.begin() as session:
        linked = await session.get(TableColumn, UUID(link["id"]))
        assert linked is not None
        await kinds.store_links(
            session, linked, here[0], kinds.LinkEdit(None, [str(there[0]), str(there[1])])
        )
    assert await read_back(app, link["id"], here[0]) == [there[0], there[1]]
    assert await read_back(app, partner, there[0]) == [here[0]]
    assert await read_back(app, partner, there[2]) is None
    async with app.state.sessions.begin() as session:
        other = await session.get(TableColumn, UUID(partner))
        assert other is not None
        await kinds.store_links(session, other, there[0], kinds.LinkEdit([str(here[1])]))
    assert await read_back(app, link["id"], here[1]) == [there[0]]
    assert await read_back(app, link["id"], here[0]) == [there[1]]


async def test_a_file_expression_names_its_table(app: FastAPI, join: Join) -> None:
    ada, _, _, table = await setup(join, app)
    column = await new_column(ada, table, "Docs", "link", {"table": table})
    async with app.state.sessions() as session:
        loaded = await session.get(TableColumn, UUID(column["id"]))
        assert loaded is not None
        loaded.kind = "file"
        context = reads.Context({}, "UTC", date(2026, 1, 1), datetime(2026, 1, 1, tzinfo=UTC))
        assert "row_files" in str(reads.read(loaded, TableRow, context))


async def test_a_change_within_a_kind_drops_only_the_choices_that_are_gone(
    app: FastAPI, join: Join
) -> None:
    ada, team, _, table = await setup(join, app)
    options = {"choices": [{"name": "A", "colour": "red"}, {"name": "B", "colour": "blue"}]}
    column = await new_column(ada, table, "Pick", "choices", options)
    a, b = (c["id"] for c in column["options"]["choices"])
    only_b = {"choices": [{"id": b, "name": "B", "colour": "blue"}]}
    current = column["options"]
    new_options = kinds.settle("choices", only_b, current)
    assert await convert(app, team, column["id"], "choices", new_options, [a, b]) == ([b], True)
    assert await convert(app, team, column["id"], "choices", new_options, [b]) == ([b], False)
    assert await convert(app, team, column["id"], "choices", new_options, [a]) == (None, True)


async def test_a_change_across_kinds_matches_text_to_choice_names(app: FastAPI, join: Join) -> None:
    ada, team, _, table = await setup(join, app)
    text = (await new_column(ada, table, "Tag", "text"))["id"]
    options = {
        "choices": [{"name": "To do", "colour": "grey"}, {"name": "Done", "colour": "green"}]
    }
    choices = kinds.settle("choices", options)
    choice = kinds.settle("choice", options)
    assert await convert(app, team, text, "choice", choice, "done") == (
        choice["choices"][1]["id"],
        False,
    )
    assert await convert(app, team, text, "choice", choice, "Nope") == (None, True)
    assert await convert(app, team, text, "choices", choices, "To do, Done") == (
        [choices["choices"][0]["id"], choices["choices"][1]["id"]],
        False,
    )
    assert await convert(app, team, text, "choices", choices, "To do, Nope") == (None, True)
    assert await convert(app, team, text, "number", {}, "12") == ("12", False)
    assert await convert(app, team, text, "number", {}, "twelve") == (None, True)


async def test_a_value_with_no_text_is_lost_when_it_changes_kind(app: FastAPI, join: Join) -> None:
    ada, team, _, table = await setup(join, app)
    who = (await new_column(ada, table, "Who", "person"))["id"]
    assert await convert(app, team, who, "text", {}, str(UUID(int=2))) == (None, True)
    box = (await new_column(ada, table, "Box", "checkbox"))["id"]
    assert await convert(app, team, box, "text", {}, True) == ("true", False)
    assert await convert(app, team, box, "text", {}, None) == (None, True)
    text = (await new_column(ada, table, "Words", "text"))["id"]
    assert await convert(app, team, text, "checkbox", {}, "yes") == (None, True)


async def test_choices_and_text_convert_both_ways_and_plain_values_stay(
    app: FastAPI, join: Join
) -> None:
    ada, team, _, table = await setup(join, app)
    options = {
        "choices": [{"name": "To do", "colour": "grey"}, {"name": "Done", "colour": "green"}]
    }
    pick = await new_column(ada, table, "Pick", "choice", options)
    many = await new_column(ada, table, "Many", "choices", options)
    plain = (await new_column(ada, table, "Plain", "text"))["id"]
    todo, done = (c["id"] for c in pick["options"]["choices"])
    unknown = str(UUID(int=9))
    assert await convert(app, team, pick["id"], "text", {}, todo) == ("To do", False)
    assert await convert(app, team, pick["id"], "text", {}, unknown) == (None, True)
    many_todo, many_done = (c["id"] for c in many["options"]["choices"])
    both = [many_todo, many_done]
    assert await convert(app, team, many["id"], "text", {}, both) == ("To do, Done", False)
    assert await convert(app, team, many["id"], "text", {}, [unknown]) == (None, True)
    assert await convert(app, team, plain, "text", {}, "same") == ("same", False)


async def test_a_text_with_a_comma_matches_a_choice_whose_name_has_one(
    app: FastAPI, join: Join
) -> None:
    ada, team, _, table = await setup(join, app)
    tag = (await new_column(ada, table, "Tag", "text"))["id"]
    choices = kinds.settle("choices", {"choices": [{"name": "Red, big", "colour": "red"}]})
    assert await convert(app, team, tag, "choices", choices, "Red, big") == (
        [choices["choices"][0]["id"]],
        False,
    )
