"""Every formula function and operator with values that would fail a statement if they were not
kept in range: huge numbers and counts, dates at the edges, empty cells, and the BLANK() that
takes the type of its neighbours. Each one answers a value or a sentence, never a failed query."""

from typing import Any

import pytest
from fastapi import FastAPI
from test_tables_formula_values import evaluate, table_with_ana
from test_tables_rows import add_rows, new_column
from test_teams import Join

from app.config import Settings

VALUES: dict[str, Any] = {
    # Blanks take the type of the other arm.
    'MIN({Amount}, BLANK()) & ""': "2.5",
    'MAX(BLANK(), 3) & ""': "3",
    'IF(TRUE, BLANK(), 2) & ""': None,
    '{Gap} & ""': None,
    # Text.
    'UPPER({Name} & "ß")': "ANAß",
    'LOWER("ÀÉ")': "àé",
    'TRIM("  a  ") & "|"': "a|",
    'LEFT({Long}, 0) & "x"': "x",
    'LEFT({Long}, 1000000000000) & ""': "w" * 1000,
    "LEN(LEFT({Long}, -5))": "0",
    "LEN(RIGHT({Long}, 3))": "3",
    'LEFT({Name}, 2.7) & ""': "Ana",
    'RIGHT({Name}, -1) & "|"': "|",
    "LEN({Long} & {Long} & {Long})": "3000",
    'CONTAINS("Ana", "ANA")': True,
    'CONTAINS({Name}, "")': True,
    'CONTAINS({Long}, "w")': True,
    'CONTAINS({Tags}, "blue")': True,
    "LOWER({Tags})": "red, blue",
    "UPPER({Pick})": "RED",
    "LEN({Tags})": "9",
    # Numbers.
    "{Amount} / 3 * 3": "2.499999",
    "ROUND({Amount} / 3, 6)": "0.833333",
    "ROUND({Amount}, 99)": "2.5",
    "ROUND({Amount}, -99)": "3",
    "ROUND({Amount}, 2.5)": "2.5",
    "ROUND(999999999999999, 6)": "999999999999999",
    "ABS(-{Amount})": "2.5",
    "ABS(-999999999999999)": "999999999999999",
    "(-999999999999999) - 999999999999999": None,
    "999999999999999 + 999999999999999": None,
    "0 * 99999999999999": "0",
    "1 - 1": "0",
    # Comparisons and checkboxes.
    "{Amount} < {Gap}": False,
    "{Amount} != {Gap}": True,
    "{Gap} != {Gap}": False,
    "{Gap} = {Gap}": True,
    '{Pick} = "Red"': True,
    '"a" < "b"': True,
    'AND({Flag}, {Flag2}) & ""': "FALSE",
    "OR({Flag2}, {Flag})": True,
    'IF({Flag}, "a", "b")': "a",
    "IF({Flag2}, 1, 2)": "2",
    # Dates and moments.
    'DATEADD({Day}, 1000000, "days")': "4764-01-31",
    'DATEADD({Day}, 4999, "years")': "7025-03-05",
    'DATEADD({Day}, 99999, "years")': None,
    'DATEADD({Day}, -5, "months")': "2025-10-05",
    'DATEADD({Day}, -3000, "years")': None,
    'DATEADD({Day}, 2999999999, "weeks")': None,
    'DATEADD({Day}, -2999999999, "months")': None,
    'DATEADD({Day}, 1, "weeks") & ""': "2026-03-12",
    'DATEADD(NOW(), -4999, "years") & ""': None,
    'DATEADD(TODAY(), 14, "days") = TODAY()': False,
    'DATEDIFF(TODAY(), DATEADD(TODAY(), 14, "days"), "weeks")': "2",
    'DATEDIFF(TODAY(), DATEADD(TODAY(), 5000, "years"), "months")': "60000",
    'DATEDIFF({Day}, {Day}, "days")': "0",
    'DATEDIFF({Day}, DATEADD({Day}, 1, "years"), "months")': "12",
    'DATEDIFF({Day}, DATEADD({Day}, 2999999, "days"), "years")': None,
    'DATEDIFF(DATEADD(NOW(), -4000, "years"), NOW(), "years")': None,
    'DATEDIFF(NOW(), DATEADD(NOW(), 5000, "years"), "hours") > 43000000': True,
    'LEN(NOW() & "")': "19",
    'YEAR(DATEADD({Day}, 1, "years")) * 1': "2027",
    'YEAR(DATEADD(TODAY(), 1000000, "days"))': "4764",
    "YEAR({Day})": "2026",
    "MONTH({Day})": "3",
    "DAY({Day})": "5",
    '{Day} & ""': "2026-03-05",
    '{Day} = DATEADD({Day}, 0, "days")': True,
    "{Day} < TODAY()": True,
    "TODAY() = {Day}": False,
    'MIN({Day}, DATEADD({Day}, 1, "days")) & ""': "2026-03-05",
    'IF({Flag}, {Day}, DATEADD({Day}, 1, "days")) & ""': "2026-03-05",
    'IF({Flag2}, {Day}, DATEADD({Day}, 1, "days")) & ""': "2026-03-06",
    "NOT(IF({Flag2}, TRUE, FALSE))": True,
    'DATEDIFF({Day}, DATEADD({Day}, -3, "months"), "months")': "-3",
    'DATEDIFF(DATEADD({Day}, -40, "days"), {Day}, "weeks")': "5",
    '({Amount} > 2) & ""': "TRUE",
    "MAX({Amount}, {Gap}, 1)": "2.5",
    "ROUND(-2.5, 0)": "-3",
    "-{Gap}": None,
    'LEN(TRIM("   "))': "0",
    'CONTAINS("", "")': True,
}

ERRORS: dict[str, str] = {
    'MIN({Pick}, "A")': "MIN needs numbers or dates.",
    "MIN({Day}, NOW())": "MIN needs numbers or dates.",
    "LEN({Day})": "LEN needs text.",
    'DATEDIFF({Day}, {Gap}, "days")': "DATEDIFF needs two dates or two moments.",
    'DATEDIFF({Day}, {Day}, "hours")': "DATEDIFF needs two moments to count hours.",
    'DATEADD(NOW(), 1, "hours")': (
        "DATEADD takes days, weeks, months or years as text in the last place."
    ),
    "AND()": "Position 1: AND takes 1 to 20 values.",
}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


async def test_every_function_and_operator_answers_a_value_or_a_sentence(
    app: FastAPI, join: Join
) -> None:
    ada, table = await table_with_ana(join, app)
    for formula, expected in VALUES.items():
        assert await evaluate(ada, table, formula) == expected, formula
    for formula, sentence in ERRORS.items():
        assert await evaluate(ada, table, formula) == sentence, formula


async def test_choices_read_their_names_in_the_order_of_the_cell(app: FastAPI, join: Join) -> None:
    ada, table = await table_with_ana(join, app)
    choices = [{"name": "Red", "colour": "red"}, {"name": "Blue", "colour": "blue"}]
    mine = await new_column(ada, table, "Mine", "choices", {"choices": choices})
    red, blue = (c["id"] for c in mine["options"]["choices"])
    await add_rows(ada, table, [{"cells": {mine["id"]: [blue, red]}}])
    assert await evaluate(ada, table, "{Mine}") == "Blue, Red"
    assert await evaluate(ada, table, "LOWER({Mine})") == "blue, red"


async def test_a_formula_of_the_longest_size_keeps_working_with_its_titles_as_ids(
    app: FastAPI, join: Join
) -> None:
    """Typed with titles it is under 5,000 characters; with ids in braces it is longer. Reading
    it back must not refuse the longer text."""
    ada, table = await table_with_ana(join, app)
    groups = ", ".join("MIN(" + ", ".join(["{Amount}"] * 20) + ")" for _ in range(20))
    formula = f"MIN({groups})"
    assert len(formula) < 5000
    assert await evaluate(ada, table, formula) == "2.5"
