"""Each operand of a formula is written once in its SQL, so nesting adds a fixed amount of text for
each level, and a formula 28 levels deep answers quickly over real rows."""

import time
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi import FastAPI
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.compiler import SQLCompiler
from test_tables_filters import made_table
from test_tables_rows import add_rows, new_column
from test_teams import Join

from app.config import Settings
from app.models import TableColumn, TableRow
from app.tables.formula_parse import FormulaError, parse
from app.tables.formula_sql import expression
from app.tables.reads import Context

DEPTH = 28
GROWTH_LIMIT = 40

# Each template takes one part of its kind and wraps it in a formula, so that it nests.
CASES = [
    ("({} + 1)", "number"),
    ("({} - 1)", "number"),
    ("({} * 1)", "number"),
    ("({} / 1)", "number"),
    ("(-{})", "number"),
    ("ABS({})", "number"),
    ("ROUND({}, 2)", "number"),
    ("MIN({}, 5)", "number"),
    ("MAX({}, 5)", "number"),
    ("IF({} < 1, 1, 0)", "number"),
    ("IF({} <= 1, 1, 0)", "number"),
    ("IF({} > 1, 1, 0)", "number"),
    ("IF({} >= 1, 1, 0)", "number"),
    ("IF({} = 1, 1, 0)", "number"),
    ("IF({} != 1, 1, 0)", "number"),
    ('({} & "x")', "text"),
    ("UPPER({})", "text"),
    ("LOWER({})", "text"),
    ("TRIM({})", "text"),
    ("LEFT({}, 5000)", "text"),
    ("RIGHT({}, 5000)", "text"),
    ('IF({} = "a", "b", "c")', "text"),
    ('IF({} < "a", "b", "c")', "text"),
    ("NOT({})", "checkbox"),
    ("AND({}, TRUE)", "checkbox"),
    ("OR({}, FALSE)", "checkbox"),
    ('DATEADD({}, 1, "days")', "date"),
    ('DATEADD({}, 1, "weeks")', "date"),
    ('DATEADD({}, 1, "months")', "date"),
    ('DATEADD({}, 1, "years")', "date"),
    ('DATEADD({}, 1, "days")', "moment"),
    ('DATEADD({}, 1, "months")', "moment"),
]
BASES = {
    "number": ("Amount", "number", {}),
    "text": ("Name", "text", {}),
    "checkbox": ("Flag", "checkbox", {}),
    "date": ("Day", "date", {}),
    "moment": ("Moment", "date", {"time": True}),
}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


def column_of(kind: str, title: str, options: dict[str, object]) -> TableColumn:
    return TableColumn(
        id=uuid4(),
        table_id=uuid4(),
        title=title,
        kind=kind,
        options=options,
        position=1,
    )


def base_of(family: str) -> TableColumn:
    title, kind, options = BASES[family]
    return column_of(kind, title, options)


def context_for(*columns: TableColumn) -> Context:
    found = {str(column.id): column for column in columns}
    return Context(found, "UTC", date(2026, 12, 31), datetime(2026, 12, 31, tzinfo=UTC))


def nest(template: str, base: str, depth: int) -> str:
    """The template applied `depth` times, each time to the text so far, `base` at the bottom."""
    text = base
    for _ in range(depth):
        text = template.format(text)
    return text


def parses(text: str) -> bool:
    try:
        parse(text, typed=False)
    except FormulaError:
        return False
    return True


def deepest(template: str, ref: str) -> int:
    """The most levels of the template the parser takes, at most DEPTH. A template that counts
    more than one of the parser's levels for each of its own stops before DEPTH, at MAX_DEPTH."""
    levels = 1
    while levels < DEPTH and parses(nest(template, ref, levels + 1)):
        levels += 1
    return levels


def compiled(text: str, ctx: Context) -> SQLCompiler:
    return expression(parse(text, typed=False), TableRow, ctx).compile(dialect=postgresql.dialect())


@pytest.mark.parametrize(("template", "family"), CASES)
def test_nesting_adds_a_fixed_amount_of_sql(template: str, family: str) -> None:
    """Stops at the first level that grows too much, so that a blow-up fails at once."""
    base = base_of(family)
    ctx = context_for(base)
    ref = f"{{{base.id}}}"
    one = len(str(compiled(nest(template, ref, 1), ctx)))
    for depth in range(2, deepest(template, ref) + 1):
        size = len(str(compiled(nest(template, ref, depth), ctx)))
        assert size < GROWTH_LIMIT * one, f"depth {depth}: {size} against {one} characters"


@pytest.mark.parametrize(("template", "family"), CASES)
def test_each_operand_is_written_once(template: str, family: str) -> None:
    """The column's value is read once per level, so it is bound once per level."""
    base = base_of(family)
    ctx = context_for(base)
    ref = f"{{{base.id}}}"
    for depth in range(1, deepest(template, ref) + 1):
        text = nest(template, ref, depth)
        values = list(compiled(text, ctx).params.values())
        assert values.count(str(base.id)) == 1, f"depth {depth}: {text}"


# Functions that cannot nest (their result is not their argument's type) are checked one level deep.
SINGLE = [
    ("LEN({})", "text"),
    ('CONTAINS({}, "a")', "text"),
    ("YEAR({})", "date"),
    ("MONTH({})", "moment"),
    ('DATEDIFF({}, TODAY(), "months")', "date"),
    ('DATEDIFF(TODAY(), {}, "years")', "date"),
    ('DATEDIFF({}, NOW(), "weeks")', "moment"),
    ('DATEDIFF({}, NOW(), "hours")', "moment"),
]


@pytest.mark.parametrize(("template", "family"), SINGLE)
def test_a_single_level_reads_its_column_once(template: str, family: str) -> None:
    base = base_of(family)
    ctx = context_for(base)
    text = template.format(f"{{{base.id}}}")
    values = list(compiled(text, ctx).params.values())
    assert values.count(str(base.id)) == 1, text


async def test_a_formula_28_levels_deep_over_200_rows_answers_in_under_2_seconds(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    rows = [{"cells": {name: f"row {n}", amount: str(n)}} for n in range(200)]
    await add_rows(ada, table, rows)
    text = nest("({} + 1)", "{Amount}", DEPTH)
    made = await ada.post(
        f"/api/tables/{table}/columns",
        json={"title": "Deep", "kind": "formula", "options": {"formula": text}},
    )
    assert made.status_code == 201, made.text
    deep = made.json()["id"]
    started = time.perf_counter()
    page = await ada.post(f"/api/tables/{table}/query", json={"limit": 200})
    elapsed = time.perf_counter() - started
    assert page.status_code == 200, page.text
    shown = {row["cells"][name]: row["cells"][deep] for row in page.json()["rows"]}
    assert len(shown) == 200
    assert Decimal(shown["row 7"]) == 7 + DEPTH
    assert elapsed < 2.0, f"{elapsed:.2f} seconds"
