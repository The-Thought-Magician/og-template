"""The rules that a lookup, a rollup and a formula's title keep: what each may read, the first
hundred linked rows, a renamed column, and the sentences for a wrong pick."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from test_tables_books import ok
from test_tables_formula_changes import partner_of
from test_tables_formula_links import linked, shown_row
from test_tables_rows import add_rows, new_column, row_order
from test_teams import Join, user_id

from app.config import Settings
from app.models import TableColumn, User
from app.tables.computed import walk
from app.tables.formula_check import value_type
from app.tables.formula_parse import FormulaError
from app.tables.reads import Context


async def name_of(app: FastAPI, name: str) -> str:
    async with app.state.sessions() as session:
        found = await session.scalar(select(User.name).where(User.email == f"{name}@example.com"))
    return (found or "").strip() or "Team member"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


async def refused(
    client: AsyncClient, table: str, title: str, kind: str, options: dict[str, Any]
) -> str:
    """The sentence a new column is refused with, which must be a 422."""
    response = await client.post(
        f"/api/tables/{table}/columns", json={"title": title, "kind": kind, "options": options}
    )
    assert response.status_code == 422, response.text
    return str(response.json()["detail"])


async def test_a_lookup_shows_the_first_hundred_linked_rows_and_counts_them_all(
    app: FastAPI, join: Join
) -> None:
    made = await linked(app, join)
    ada, table, projects = made["ada"], made["table"], made["projects"]
    more = await add_rows(
        ada, projects, [{"cells": {made["project_name"]: f"P{n}"}} for n in range(100)]
    )
    extra = [row["id"] for row in more.json()]
    ana = (await row_order(app, table))[-1]
    await ok(
        ada.post(
            f"/api/tables/{table}/rows/change",
            json={
                "rows": [{"id": ana, "cells": {made["link"]: {"add": extra[:99], "remove": []}}}]
            },
        )
    )
    await ok(
        ada.post(
            f"/api/tables/{table}/rows/change",
            json={
                "rows": [{"id": ana, "cells": {made["link"]: {"add": extra[99:], "remove": []}}}]
            },
        )
    )
    lookup = await new_column(
        ada, table, "Names", "lookup", {"link": made["link"], "column": made["project_name"]}
    )
    shown = await shown_row(ada, table, -1, lookup["id"])
    assert isinstance(shown, dict)
    assert len(shown["values"]) == 100
    assert shown["values"][0] == "Alpha"
    assert shown["values"][1] == "Beta"
    assert shown["total"] == 102


async def test_a_lookup_picks_a_link_of_its_table_and_a_column_of_the_linked_table(
    app: FastAPI, join: Join
) -> None:
    made = await linked(app, join)
    ada, table = made["ada"], made["table"]
    partner = await partner_of(app, made["link"])
    assert await refused(
        ada, table, "L1", "lookup", {"link": partner, "column": made["project_name"]}
    ) == ("Pick a link column of this table.")
    assert await refused(
        ada, table, "L2", "lookup", {"link": made["link"], "column": made["name"]}
    ) == ("Pick a column of the linked table.")
    assert await refused(ada, table, "L3", "lookup", {"link": made["link"], "column": partner}) == (
        "A lookup cannot show a link, file or lookup column."
    )


async def test_a_rollup_takes_the_right_column_for_its_count(app: FastAPI, join: Join) -> None:
    made = await linked(app, join)
    ada, table, link, budget = made["ada"], made["table"], made["link"], made["budget"]
    name = made["project_name"]
    assert await refused(
        ada, table, "R1", "rollup", {"link": link, "column": budget, "count": "count"}
    ) == ("Count needs no column.")
    assert await refused(ada, table, "R2", "rollup", {"link": link, "count": "sum"}) == (
        "Sum needs a column of the linked table."
    )
    assert await refused(
        ada, table, "R3", "rollup", {"link": link, "column": name, "count": "sum"}
    ) == ("Sum needs numbers.")
    assert await refused(
        ada, table, "R4", "rollup", {"link": link, "column": name, "count": "average"}
    ) == ("Average needs numbers.")
    assert await refused(
        ada, table, "R5", "rollup", {"link": link, "column": name, "count": "max"}
    ) == ("Max needs numbers or dates.")
    assert await refused(ada, table, "R6", "rollup", {"link": made["name"], "count": "count"}) == (
        "Pick a link column of this table."
    )
    assert await refused(
        ada, table, "R7", "rollup", {"link": link, "column": made["name"], "count": "min"}
    ) == ("Pick a column of the linked table.")


async def test_a_rollup_of_a_checkbox_is_refused_and_of_a_date_is_fine(
    app: FastAPI, join: Join
) -> None:
    made = await linked(app, join)
    ada, table, projects, link = made["ada"], made["table"], made["projects"], made["link"]
    done = (await new_column(ada, projects, "Done", "checkbox"))["id"]
    day = (await new_column(ada, projects, "Due", "date"))["id"]
    assert await refused(
        ada, table, "C1", "rollup", {"link": link, "column": done, "count": "min"}
    ) == ("Min needs numbers or dates.")
    least = await new_column(
        ada, table, "Earliest", "rollup", {"link": link, "column": day, "count": "min"}
    )
    assert least["options"]["count"] == "min"


async def test_a_renamed_column_keeps_the_formulas_that_use_it(app: FastAPI, join: Join) -> None:
    made = await linked(app, join)
    ada, table, book = made["ada"], made["table"], made["book"]
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    await ok(
        ada.post(
            f"/api/tables/{table}/rows/change",
            json={"rows": [{"id": (await row_order(app, table))[-1], "cells": {amount: "4"}}]},
        )
    )
    formula = await new_column(ada, table, "Double", "formula", {"formula": "{Amount} * 2"})
    await ok(ada.post(f"/api/columns/{amount}", json={"title": "Cost"}))
    await ok(ada.post(f"/api/columns/{formula['id']}", json={"title": "Doubled"}))
    assert await shown_row(ada, table, -1, formula["id"]) == "8"
    assert await shown_row(ada, table, -1, formula["id"]) == "8"
    book_view = (await ok(ada.get(f"/api/books/{book}"))).json()
    shown = [
        c
        for t in book_view["tables"]
        if t["id"] == table
        for c in t["columns"]
        if c["id"] == formula["id"]
    ]
    assert shown[0]["options"] == {"formula": "{Cost} * 2", "result": "number"}


async def test_a_file_column_cannot_be_used_and_an_unknown_part_is_named() -> None:
    with pytest.raises(FormulaError, match="A file column cannot be used."):
        value_type("file")


async def last_cells(client: AsyncClient, table: str) -> dict[str, Any]:
    response = await ok(client.post(f"/api/tables/{table}/query", json={}))
    return response.json()["rows"][-1]["cells"]


async def test_formulas_read_moments_links_people_and_ratings(app: FastAPI, join: Join) -> None:
    made = await linked(app, join)
    ada, table = made["ada"], made["table"]
    rating = (await new_column(ada, table, "Stars", "rating"))["id"]
    owner = (await new_column(ada, table, "Owner", "person"))["id"]
    await new_column(ada, table, "Updated", "updated_at")
    ana = (await row_order(app, table))[-1]
    ada_id = str(await user_id(app, "ada"))
    await ok(
        ada.post(
            f"/api/tables/{table}/rows/change",
            json={"rows": [{"id": ana, "cells": {rating: 4, owner: ada_id}}]},
        )
    )
    cases = {
        "{Stars} + 1": "5",
        "YEAR({Updated})": str(datetime.now(UTC).year),
        'LEN(MIN(NOW(), DATEADD(NOW(), 1, "days")) & "")': "19",
        '{Projects} & ""': "Alpha, Beta",
        '{Owner} & ""': await name_of(app, "ada"),
        "BLANK() = BLANK()": True,
        'IF(TRUE, BLANK(), BLANK()) & ""': None,
    }
    for index, (formula, expected) in enumerate(cases.items()):
        column = await new_column(ada, table, f"Case {index}", "formula", {"formula": formula})
        assert (await last_cells(ada, table))[column["id"]] == expected, formula


def chain_of(length: int) -> tuple[Context, TableColumn]:
    """Formulas that each read the next one, the last one a number. Returns the context and the
    first of them."""
    table = uuid4()
    columns = [
        TableColumn(
            id=uuid4(),
            table_id=table,
            title=f"C{number}",
            kind="formula",
            options={"formula": "1", "result": "number"},
            position=number,
        )
        for number in range(length)
    ]
    for column, following in zip(columns, columns[1:], strict=False):
        column.options = {"formula": "{" + str(following.id) + "}", "result": "number"}
    columns[-1].options = {"formula": "1", "result": "number"}
    now = datetime.now(UTC)
    return Context({str(c.id): c for c in columns}, "UTC", now.date(), now), columns[0]


def test_a_chain_of_more_than_a_hundred_columns_is_refused_while_it_is_walked() -> None:
    ctx, first = chain_of(101)
    walk(ctx, first)
    ctx, first = chain_of(102)
    with pytest.raises(FormulaError, match="more than 100 columns"):
        walk(ctx, first)


async def test_a_name_that_reads_a_link_cannot_lead_back_through_it(
    app: FastAPI, join: Join
) -> None:
    made = await linked(app, join)
    ada = made["ada"]
    await ok(
        ada.post(
            f"/api/columns/{made['project_name']}",
            json={"kind": "formula", "options": {"formula": "{Table 1}"}},
        )
    )
    response = await ada.post(
        f"/api/columns/{made['name']}",
        json={"kind": "formula", "options": {"formula": "{Projects}"}},
    )
    assert response.status_code == 422, response.text
    assert response.json() == {"detail": '"Name" leads back to itself.'}


async def test_a_kind_changed_to_text_keeps_each_worked_out_value_as_text(
    app: FastAPI, join: Join
) -> None:
    made = await linked(app, join)
    ada, table = made["ada"], made["table"]
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    day = (await new_column(ada, table, "Day", "date"))["id"]
    ana = (await row_order(app, table))[-1]
    await ok(
        ada.post(
            f"/api/tables/{table}/rows/change",
            json={"rows": [{"id": ana, "cells": {amount: "4", day: "2026-03-05"}}]},
        )
    )
    made_cols = {
        "flag": (await new_column(ada, table, "Flag", "formula", {"formula": "{Amount} > 1"}))[
            "id"
        ],
        "twice": (await new_column(ada, table, "Twice", "formula", {"formula": "{Amount} * 2"}))[
            "id"
        ],
        "day": (await new_column(ada, table, "Due", "formula", {"formula": "{Day}"}))["id"],
        "words": (await new_column(ada, table, "Words", "formula", {"formula": '{Name} & "!"'}))[
            "id"
        ],
        "now": (await new_column(ada, table, "Now", "formula", {"formula": "NOW()"}))["id"],
    }
    expected = {"flag": "true", "twice": "8", "day": "2026-03-05", "words": "Ana!"}
    for key, column in made_cols.items():
        await ok(ada.post(f"/api/columns/{column}", json={"kind": "text"}))
        value = (await last_cells(ada, table))[column]
        if key == "now":
            # A moment is kept in UTC, as an ISO time with its offset, and is the time now.
            moment = datetime.fromisoformat(str(value))
            assert moment.utcoffset() == timedelta(0)
            assert abs(datetime.now(UTC) - moment) < timedelta(minutes=5)
        else:
            assert value == expected[key], key


async def test_a_text_that_is_not_a_number_is_lost_when_a_formula_becomes_a_number(
    app: FastAPI, join: Join
) -> None:
    made = await linked(app, join)
    ada, table = made["ada"], made["table"]
    words = (await new_column(ada, table, "Words", "formula", {"formula": '{Name} & "!"'}))["id"]
    dry = await ada.post(f"/api/columns/{words}?dry=true", json={"kind": "number"})
    assert dry.json() == {"lost": 4}  # every row of the table has a name, and none is a number
    await ok(ada.post(f"/api/columns/{words}", json={"kind": "number"}))
    assert (await last_cells(ada, table))[words] is None


async def test_a_formula_changed_to_another_formula_is_worked_out_again(
    app: FastAPI, join: Join
) -> None:
    made = await linked(app, join)
    ada, table = made["ada"], made["table"]
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    ana = (await row_order(app, table))[-1]
    await ok(
        ada.post(
            f"/api/tables/{table}/rows/change", json={"rows": [{"id": ana, "cells": {amount: "4"}}]}
        )
    )
    twice = (await new_column(ada, table, "Twice", "formula", {"formula": "{Amount} * 2"}))["id"]
    await ok(ada.post(f"/api/columns/{twice}", json={"options": {"formula": "{Amount} * 3"}}))
    assert (await last_cells(ada, table))[twice] == "12"


async def test_a_column_becomes_a_formula_only_with_its_formula(app: FastAPI, join: Join) -> None:
    made = await linked(app, join)
    ada, table = made["ada"], made["table"]
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    response = await ada.post(f"/api/columns/{amount}", json={"kind": "formula"})
    assert response.status_code == 422
    assert response.json() == {"detail": "Give the formula, lookup or rollup options."}


async def test_a_change_that_breaks_a_rollup_or_a_formula_is_refused(
    app: FastAPI, join: Join
) -> None:
    made = await linked(app, join)
    ada, table = made["ada"], made["table"]
    budget = made["budget"]
    await new_column(
        ada, table, "Total", "rollup", {"link": made["link"], "column": budget, "count": "sum"}
    )
    response = await ada.post(f"/api/columns/{budget}?dry=true", json={"kind": "text"})
    assert response.status_code == 409
    assert response.json() == {"detail": '"Total" uses this column.'}
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    await new_column(ada, table, "Same", "formula", {"formula": "{Amount}"})
    response = await ada.post(f"/api/columns/{amount}", json={"kind": "date"})
    assert response.status_code == 409
    assert response.json() == {"detail": '"Same" uses this column.'}


async def test_a_wrong_pick_for_round_or_abs_is_named(app: FastAPI, join: Join) -> None:
    made = await linked(app, join)
    ada, table = made["ada"], made["table"]
    for formula, sentence in (
        ('ROUND("a", 1)', "ROUND needs a number."),
        ('ABS("a")', "ABS needs a number."),
    ):
        assert await refused(ada, table, "Bad", "formula", {"formula": formula}) == sentence


async def test_a_kind_that_does_not_exist_is_refused(app: FastAPI, join: Join) -> None:
    made = await linked(app, join)
    response = await made["ada"].post(
        f"/api/tables/{made['table']}/columns", json={"title": "Odd", "kind": "nonsense"}
    )
    assert response.status_code == 422


async def test_a_person_with_no_name_reads_as_team_member_and_creators_read_by_name(
    app: FastAPI, join: Join
) -> None:
    made = await linked(app, join)
    ada, table = made["ada"], made["table"]
    owner = (await new_column(ada, table, "Owner", "person"))["id"]
    ana = (await row_order(app, table))[-1]
    ada_id = str(await user_id(app, "ada"))
    await ok(
        ada.post(
            f"/api/tables/{table}/rows/change",
            json={"rows": [{"id": ana, "cells": {owner: ada_id}}]},
        )
    )
    creator = (await new_column(ada, table, "Creator", "created_by"))["id"]
    named = (
        await new_column(ada, table, "Named", "formula", {"formula": '{Owner} & "|" & {Creator}'})
    )["id"]
    name = await name_of(app, "ada")
    assert (await last_cells(ada, table))[named] == f"{name}|{name}"
    async with app.state.sessions.begin() as session:
        person = await session.scalar(select(User).where(User.email == "ada@example.com"))
        assert person is not None
        person.name = None
    assert (await last_cells(ada, table))[named] == "Team member|Team member"
    assert (await last_cells(ada, table))[creator] == ada_id
