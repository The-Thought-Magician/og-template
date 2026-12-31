"""What each formula function and operator gives, against the real database: good values, empty
cells, edges, and values that would fail a statement if they were not kept in range."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from test_tables_books import column_named, ok
from test_tables_rows import add_rows, new_column, setup
from test_teams import Join

from app.config import Settings

ROW = "Ana"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


async def evaluate(client: AsyncClient, table: str, formula: str) -> object:
    """The value a formula gives on the row Ana, or the sentence it is refused with."""
    body = {"title": f"F {uuid4().hex[:8]}", "kind": "formula", "options": {"formula": formula}}
    made = await client.post(f"/api/tables/{table}/columns", json=body)
    if made.status_code != 201:
        assert made.status_code == 422, made.text
        return made.json()["detail"]
    column = made.json()["id"]
    response = await ok(client.post(f"/api/tables/{table}/query", json={}))
    await ok(client.delete(f"/api/columns/{column}"))
    return response.json()["rows"][-1]["cells"][column]


async def table_with_ana(join: Join, app: FastAPI) -> tuple[AsyncClient, str]:
    """A table whose last row is Ana. Her cells: 2.5 amount, a date, a long text, ticked boxes,
    a choice and two choices. Gap is a number that she does not have."""
    ada, _, _, table, _ = await setup(join, app)
    name = await column_named(app, table, "Name")
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    await new_column(ada, table, "Gap", "number")
    day = (await new_column(ada, table, "Day", "date"))["id"]
    await new_column(ada, table, "Words", "text")
    long = (await new_column(ada, table, "Long", "long_text"))["id"]
    flag = (await new_column(ada, table, "Flag", "checkbox"))["id"]
    await new_column(ada, table, "Flag2", "checkbox")
    choices = [{"name": "Red", "colour": "red"}, {"name": "Blue", "colour": "blue"}]
    pick = await new_column(ada, table, "Pick", "choice", {"choices": choices})
    tags = await new_column(ada, table, "Tags", "choices", {"choices": choices})
    red, blue = (c["id"] for c in tags["options"]["choices"])
    cells: dict[str, object] = {
        name: ROW,
        amount: "2.5",
        day: "2026-03-05",
        long: "w" * 1000,
        flag: True,
        pick["id"]: pick["options"]["choices"][0]["id"],
        tags["id"]: [red, blue],
    }
    await add_rows(ada, table, [{"cells": cells}])
    return ada, table


async def test_arithmetic_and_its_empty_and_zero_cases(app: FastAPI, join: Join) -> None:
    ada, table = await table_with_ana(join, app)
    cases = {
        "{Amount} * 2": "5",
        "{Amount} + 1": "3.5",
        "{Amount} - 10": "-7.5",
        "{Amount} / 2": "1.25",
        "{Amount} / 0": None,
        "1 / 0": None,
        "-{Amount}": "-2.5",
        "2 * -3": "-6",
        "1 + 2 * 3": "7",
        "1 / 3": "0.333333",
        "{Gap} + 1": "1",
        "{Gap} - 1": "-1",
        "{Gap} + {Gap}": None,
        "{Gap} * 2": None,
        "{Amount} + BLANK()": "2.5",
        "1.123456 * 1.000001": "1.123457",
        "99999999 * 1": "99999999",
        "100000000 * 100000000": None,
        "1000000 * 1000000000": None,
    }
    for formula, expected in cases.items():
        assert await evaluate(ada, table, formula) == expected, formula


async def test_rounding_and_absolute_values_keep_their_places_in_range(
    app: FastAPI, join: Join
) -> None:
    ada, table = await table_with_ana(join, app)
    assert await evaluate(ada, table, "ROUND({Amount}, 0)") == "3"
    assert await evaluate(ada, table, "ROUND({Amount}, 9)") == "2.5"
    assert await evaluate(ada, table, "ROUND({Amount}, -4)") == "3"
    assert await evaluate(ada, table, "ROUND(1.2345, 3)") == "1.235"
    assert await evaluate(ada, table, "ROUND({Gap}, 2)") is None
    assert await evaluate(ada, table, "ABS(-2.5)") == "2.5"
    assert await evaluate(ada, table, "ABS({Gap})") is None


async def test_text_joins_and_names_of_choices_and_checkboxes(app: FastAPI, join: Join) -> None:
    ada, table = await table_with_ana(join, app)
    assert await evaluate(ada, table, '{Name} & " is " & {Amount}') == "Ana is 2.5"
    assert await evaluate(ada, table, '{Day} & ""') == "2026-03-05"
    assert await evaluate(ada, table, '{Flag} & ""') == "TRUE"
    assert await evaluate(ada, table, '{Flag2} & ""') == "FALSE"
    assert await evaluate(ada, table, '"a" & {Gap}') == "a"
    assert await evaluate(ada, table, "{Gap} & {Gap}") is None
    assert await evaluate(ada, table, "{Pick}") == "Red"
    assert await evaluate(ada, table, "{Tags}") == "Red, Blue"
    assert await evaluate(ada, table, "{Flag} & {Amount}") == "TRUE2.5"


async def test_a_text_joined_past_twenty_thousand_characters_is_cut_there(
    app: FastAPI, join: Join
) -> None:
    ada, table = await table_with_ana(join, app)
    joined = " & ".join(["{Long}"] * 25)
    assert await evaluate(ada, table, f"LEN({joined})") == "20000"
    assert await evaluate(ada, table, f"LEN(UPPER({joined}))") == "20000"


async def test_comparisons_treat_an_empty_cell_as_a_value_only_for_equal_and_not_equal(
    app: FastAPI, join: Join
) -> None:
    ada, table = await table_with_ana(join, app)
    cases = {
        "{Amount} = 2.5": True,
        "{Amount} != 2.5": False,
        "{Gap} = {Gap}": True,
        "{Gap} != 1": True,
        "{Gap} < 1": False,
        "{Gap} >= 1": False,
        "{Amount} > {Gap}": False,
        "{Amount} >= 2.5": True,
        "{Amount} <= 2": False,
        '{Name} = "ana"': False,
        '"a" < "b"': True,
        "{Flag} = TRUE": True,
        "{Flag2} = FALSE": True,
        '{Day} < DATEADD({Day}, 1, "days")': True,
    }
    for formula, expected in cases.items():
        assert await evaluate(ada, table, formula) is expected, formula


async def test_if_and_the_boolean_functions(app: FastAPI, join: Join) -> None:
    ada, table = await table_with_ana(join, app)
    assert await evaluate(ada, table, 'IF({Flag}, "yes", "no")') == "yes"
    assert await evaluate(ada, table, "IF({Flag}, 1, 2)") == "1"
    assert await evaluate(ada, table, 'IF({Gap} > 0, "a", "b")') == "b"
    assert await evaluate(ada, table, "IF(TRUE, BLANK(), 5)") is None
    assert await evaluate(ada, table, "IF(FALSE, BLANK(), 5)") == "5"
    assert await evaluate(ada, table, "AND(TRUE, FALSE)") is False
    assert await evaluate(ada, table, "OR(FALSE, TRUE)") is True
    assert await evaluate(ada, table, "NOT(TRUE)") is False
    assert await evaluate(ada, table, "NOT({Flag2})") is True
    assert await evaluate(ada, table, "IF(1, 2, 3)") == "IF needs true or false."
    assert (
        await evaluate(ada, table, 'IF(TRUE, 1, "a")') == "IF needs two results of the same type."
    )
    assert await evaluate(ada, table, "NOT(1)") == "NOT needs true or false."
    assert await evaluate(ada, table, "AND(1, 2)") == "AND needs true or false."
    assert await evaluate(ada, table, "OR(1)") == "OR needs true or false."


async def test_text_functions_clamp_their_counts_and_refuse_other_types(
    app: FastAPI, join: Join
) -> None:
    ada, table = await table_with_ana(join, app)
    assert await evaluate(ada, table, "LEN({Name})") == "3"
    assert await evaluate(ada, table, "UPPER({Name})") == "ANA"
    assert await evaluate(ada, table, "LOWER({Name})") == "ana"
    assert await evaluate(ada, table, 'TRIM("  x  ")') == "x"
    assert await evaluate(ada, table, "LEFT({Name}, 2)") == "An"
    assert await evaluate(ada, table, "RIGHT({Name}, 2)") == "na"
    assert await evaluate(ada, table, "LEFT({Name}, -1)") is None
    assert await evaluate(ada, table, "LEFT({Name}, 100000000000000)") == "Ana"
    assert await evaluate(ada, table, "RIGHT({Name}, 100000000000000)") == "Ana"
    assert await evaluate(ada, table, "LEFT({Gap}, 2)") == "LEFT needs text, then a number."
    assert await evaluate(ada, table, 'CONTAINS({Name}, "NA")') is True
    assert await evaluate(ada, table, 'CONTAINS({Name}, "xyz")') is False
    assert await evaluate(ada, table, 'CONTAINS({Gap}, "x")') == "CONTAINS needs two texts."
    assert await evaluate(ada, table, "LEN(5)") == "LEN needs text."
    assert await evaluate(ada, table, 'LEFT({Name}, "x")') == "LEFT needs text, then a number."
    assert await evaluate(ada, table, "UPPER(5)") == "UPPER needs text."
    assert await evaluate(ada, table, 'CONTAINS(5, "a")') == "CONTAINS needs two texts."


async def test_dates_add_and_compare_in_days_weeks_months_and_years(
    app: FastAPI, join: Join
) -> None:
    ada, table = await table_with_ana(join, app)
    today = datetime.now(UTC).date().isoformat()
    assert await evaluate(ada, table, "TODAY()") == today
    cases = {
        'DATEADD({Day}, 10, "days")': "2026-03-15",
        'DATEADD({Day}, 1, "months")': "2026-04-05",
        'DATEADD({Day}, -1, "weeks")': "2026-02-26",
        'DATEADD({Day}, 1, "years")': "2027-03-05",
        'DATEADD({Day}, 10000000000, "days")': None,
        'DATEADD({Day}, -10000000000, "years")': None,
        'DATEADD({Gap}, 1, "days")': "DATEADD needs a date or a moment first.",
        'DATEDIFF({Day}, DATEADD({Day}, 10, "days"), "days")': "10",
        'DATEDIFF(DATEADD({Day}, 10, "days"), {Day}, "weeks")': "-1",
        'DATEDIFF({Day}, DATEADD({Day}, 14, "days"), "weeks")': "2",
        'DATEDIFF({Day}, DATEADD({Day}, 2, "months"), "months")': "2",
        'DATEDIFF({Day}, DATEADD({Day}, 25, "months"), "years")': "2",
        'DATEDIFF({Gap}, {Day}, "days")': "DATEDIFF needs two dates or two moments.",
        "YEAR({Day})": "2026",
        "MONTH({Day})": "3",
        "DAY({Day})": "5",
        "YEAR({Gap})": "YEAR needs a date or a moment.",
    }
    for formula, expected in cases.items():
        assert await evaluate(ada, table, formula) == expected, formula


async def test_dates_refuse_units_and_mixed_kinds_with_a_sentence(app: FastAPI, join: Join) -> None:
    ada, table = await table_with_ana(join, app)
    assert await evaluate(ada, table, 'DATEADD({Day}, 1, "fortnights")') == (
        "DATEADD takes days, weeks, months or years as text in the last place."
    )
    assert await evaluate(ada, table, 'DATEDIFF({Day}, {Day}, "hours")') == (
        "DATEDIFF needs two moments to count hours."
    )
    assert await evaluate(ada, table, 'DATEDIFF({Day}, NOW(), "days")') == (
        "DATEDIFF needs two dates or two moments."
    )
    assert await evaluate(ada, table, 'DATEADD(5, 1, "days")') == (
        "DATEADD needs a date or a moment first."
    )
    assert await evaluate(ada, table, 'DATEADD({Day}, "x", "days")') == (
        "DATEADD needs a number second."
    )
    assert await evaluate(ada, table, "DATEDIFF({Day}, {Day})") == (
        "Position 1: DATEDIFF takes 3 values."
    )


async def test_moments_work_in_the_zone_of_the_request_and_hours_count(
    app: FastAPI, join: Join
) -> None:
    ada, table = await table_with_ana(join, app)
    assert await evaluate(ada, table, 'DATEDIFF(NOW(), NOW(), "hours")') == "0"
    assert await evaluate(ada, table, "YEAR(NOW())") == str(datetime.now(UTC).year)
    assert await evaluate(ada, table, 'DATEDIFF(NOW(), DATEADD(NOW(), 1, "days"), "days")') == "1"


async def test_min_and_max_skip_empty_values_and_refuse_text(app: FastAPI, join: Join) -> None:
    ada, table = await table_with_ana(join, app)
    assert await evaluate(ada, table, "MIN(3, 1, {Gap})") == "1"
    assert await evaluate(ada, table, "MAX({Gap}, {Gap})") is None
    assert await evaluate(ada, table, 'MIN({Day}, DATEADD({Day}, 1, "days"))') == "2026-03-05"
    assert await evaluate(ada, table, 'MAX("a", "b")') == "MAX needs numbers or dates."


async def test_a_formula_must_give_one_of_its_types_and_a_bad_column_is_named(
    app: FastAPI, join: Join
) -> None:
    ada, table = await table_with_ana(join, app)
    assert await evaluate(ada, table, "BLANK()") == (
        "A formula must give text, a number, a checkbox, a date or a moment."
    )
    assert await evaluate(ada, table, "{Name} + 1") == "+ needs numbers."
    assert await evaluate(ada, table, "{Amount} = {Name}") == (
        "= needs two values of the same type."
    )
    assert await evaluate(ada, table, '-"a"') == "- needs a number."
    assert await evaluate(ada, table, "{Nope}") == "There is no column called Nope in this table."
