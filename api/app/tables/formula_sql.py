"""SQL of a formula: each part as a typed SQL expression. Values are bound, never written in.

Every result is made safe here, so no value makes a statement fail: a number of 10^15 or more, or
a date outside the years 1970 to 9000, becomes empty; numbers are rounded to 6 places; text is cut
to 20,000 characters. Arguments that set a size (DATEADD, LEFT, RIGHT, ROUND) are clamped first.
"""

import json
import operator
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Integer,
    Numeric,
    String,
    Uuid,
    and_,
    case,
    cast,
    extract,
    func,
    literal,
    not_,
    null,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB, aggregate_order_by
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from app.models import RowLink, TableColumn, TableRow, User
from app.tables.formula_check import typeof, unify
from app.tables.formula_parse import Call, Expr, Flag, Negate, Num, Pair, Ref, Text
from app.tables.kinds import link_columns
from app.tables.reads import Context, Row, family, read

TEXT_LIMIT = 20_000
NUMBER_LIMIT = 10**15
NAME_OF_MEMBER = "Team member"
DATE_LIMITS = (date(1970, 1, 1), date(9001, 1, 1))
MOMENT_LIMITS = (datetime(1970, 1, 1, tzinfo=UTC), datetime(9001, 1, 1, tzinfo=UTC))
# A step beyond these is empty. Within them a date stays inside the range that PostgreSQL's
# timestamps hold, from before 4713 BC to after the year 9000.
STEP_LIMITS = {"days": 2_000_000, "weeks": 285_000, "months": 60_000, "years": 5_000}
SQL_TYPES: dict[str, Any] = {
    "text": String(),
    "number": Numeric(21, 6),
    "checkbox": Boolean(),
    "date": Date(),
    "moment": DateTime(timezone=True),
}
COMPARE = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}


def once(
    parts: Sequence[ColumnElement[Any]], shape: Callable[..., ColumnElement[Any]]
) -> ColumnElement[Any]:
    """`shape` applied to the parts, with each part's SQL written once.

    The parts are read in a derived table, and OFFSET 0 stops PostgreSQL from merging that table
    into the query, which would copy each part's SQL wherever `shape` uses it. Without this, a
    formula that nests n levels deep is written about 2^n times. `correlate_except(None)` keeps
    the table's own SQL correlated to the row of the query that holds it.
    """
    read_once = (
        select(*(part.label(f"v{place}") for place, part in enumerate(parts)))
        .correlate_except(None)
        .offset(0)
        .subquery()
    )
    return select(shape(*read_once.c)).select_from(read_once).scalar_subquery()


def num_out(value: ColumnElement[Any]) -> ColumnElement[Any]:
    return once(
        [value],
        lambda v: case((func.abs(v) >= NUMBER_LIMIT, null()), else_=func.round(v, 6)),
    )


def text_out(value: ColumnElement[Any]) -> ColumnElement[Any]:
    return func.left(value, TEXT_LIMIT)


def day_out(value: ColumnElement[Any]) -> ColumnElement[Any]:
    low, high = DATE_LIMITS
    return once([value], lambda v: case((and_(v >= low, v < high), v), else_=null()))


def moment_out(value: ColumnElement[Any]) -> ColumnElement[Any]:
    low, high = MOMENT_LIMITS
    return once([value], lambda v: case((and_(v >= low, v < high), v), else_=null()))


def out_for(kind: str, value: ColumnElement[Any]) -> ColumnElement[Any]:
    if kind == "number":
        return num_out(value)
    if kind == "date":
        return day_out(value)
    return moment_out(value)


def whole(value: ColumnElement[Any], low: int, high: int) -> ColumnElement[Any]:
    """A number held between two whole numbers, as a whole number. Clamped before the cast."""
    return cast(func.least(func.greatest(value, low), high), Integer)


def day_of(value: ColumnElement[Any], kind: str, ctx: Context) -> ColumnElement[Any]:
    """The day of a date, or of a moment in the request's zone."""
    if kind == "moment":
        return cast(func.timezone(ctx.zone, value), Date)
    return value


def as_text(value: ColumnElement[Any], kind: str, ctx: Context) -> ColumnElement[Any]:
    """A value written as text, for `&`: numbers plainly, dates as days, moments in the zone."""
    if kind == "number":
        return cast(func.trim_scale(value), String)
    if kind == "date":
        return cast(value, String)
    if kind == "moment":
        pattern = literal('YYYY-MM-DD"T"HH24:MI:SS', String)
        return func.to_char(func.timezone(ctx.zone, value), pattern)
    if kind == "checkbox":
        return case((value, "TRUE"), else_="FALSE")
    return value


def choice_names(column: TableColumn) -> ColumnElement[Any]:
    """A JSON object from each choice's id to its name, for reading names by id."""
    names = {choice["id"]: choice["name"] for choice in column.options["choices"]}
    return cast(literal(json.dumps(names), String), JSONB)


def head_of(ctx: Context, table_id: UUID) -> TableColumn | None:
    """The name column of a table: the first of its columns, by place then id."""
    columns = [c for c in ctx.columns.values() if c.table_id == table_id]
    return min(columns, key=lambda c: (c.position, c.id), default=None)


def member_name(value: ColumnElement[Any]) -> ColumnElement[Any]:
    """The name of a team member by id. A person with no name reads as 'Team member'."""
    shown = func.coalesce(func.nullif(func.btrim(User.name), ""), NAME_OF_MEMBER)
    return select(shown).where(User.id == cast(value, Uuid)).scalar_subquery()


def choice_name(column: TableColumn, value: ColumnElement[Any]) -> ColumnElement[Any]:
    """The name of a choice held by id. A choice that is gone reads as empty."""
    return choice_names(column).op("->>", return_type=String)(value)


def choices_names(column: TableColumn, value: ColumnElement[Any]) -> ColumnElement[Any]:
    """The names of the choices held, in the order of the cell, joined with ', '."""
    listed = (
        func.jsonb_array_elements_text(value)
        .table_valued("chosen", with_ordinality="place")
        .render_derived()
    )
    name = choice_names(column).op("->>", return_type=String)(listed.c.chosen)
    names = select(func.array_agg(aggregate_order_by(name, listed.c.place))).select_from(listed)
    return func.array_to_string(names.scalar_subquery(), ", ")


def link_names(column: TableColumn, row: Row, ctx: Context) -> ColumnElement[Any]:
    """The names of the rows a link holds, in place order, joined with ', '."""
    key, mine, other = link_columns(column)
    head = head_of(ctx, UUID(column.options["table"]))
    assert head is not None, "every table has a name column"
    linked = aliased(TableRow)
    name = as_text(reference(head, linked, ctx), text_kind(head, ctx), ctx)
    names = (
        select(func.array_agg(aggregate_order_by(name, RowLink.position)))
        .select_from(RowLink)
        .join(linked, linked.id == other)
        .where(RowLink.column_id == key, mine == row.id)
    )
    return func.array_to_string(names.scalar_subquery(), ", ")


def text_kind(column: TableColumn, ctx: Context) -> str:
    """The type a column's value has once it is referenced (names are text)."""
    kind_family = family(column, ctx)
    if kind_family in ("number", "date", "moment", "checkbox"):
        return kind_family
    return "text"


def reference(column: TableColumn, row: Row, ctx: Context) -> ColumnElement[Any]:
    """A column's value as a formula reads it: by its family, or the names it holds (choices,
    people, links). A checkbox is never empty."""
    kind_family = family(column, ctx)
    value = read(column, row, ctx)
    if kind_family == "checkbox":
        return func.coalesce(value, False)
    if kind_family == "choice":
        return choice_name(column, value)
    if kind_family == "choices":
        return choices_names(column, value)
    if kind_family == "person":
        return member_name(value)
    if kind_family == "link":
        return link_names(column, row, ctx)
    if column.kind == "rating":
        return cast(value, Numeric(21, 6))
    return value


def expression(expr: Expr, row: Row, ctx: Context, want: str = "text") -> ColumnElement[Any]:
    """The SQL of a part. `want` is the type a BLANK() there takes from its neighbours, and a
    part that has a type of its own keeps that type, so every arm of a MIN or IF is one type."""
    own = typeof(expr, ctx)
    if own != "blank":
        want = own
    if isinstance(expr, Num):
        return literal(expr.value, Numeric(21, 6))
    if isinstance(expr, Text):
        return literal(expr.value, String())
    if isinstance(expr, Flag):
        return literal(expr.value, Boolean())
    if isinstance(expr, Ref):
        return reference(ctx.columns[expr.name], row, ctx)
    if isinstance(expr, Negate):
        return num_out(-expression(expr.operand, row, ctx, "number"))
    if isinstance(expr, Pair):
        return pair(expr, row, ctx)
    return call(expr, row, ctx, want)


def pair(expr: Pair, row: Row, ctx: Context) -> ColumnElement[Any]:
    if expr.op == "&":
        left = as_text(expression(expr.left, row, ctx), typeof(expr.left, ctx), ctx)
        right = as_text(expression(expr.right, row, ctx), typeof(expr.right, ctx), ctx)
        return text_out(func.concat(left, right))
    if expr.op in ("+", "-", "*", "/"):
        return arithmetic(expr, row, ctx)
    common = unify(typeof(expr.left, ctx), typeof(expr.right, ctx)) or "text"
    if common == "blank":
        common = "text"
    left = expression(expr.left, row, ctx, common)
    right = expression(expr.right, row, ctx, common)
    if expr.op == "=":
        return once([left, right], lambda a, b: a.is_not_distinct_from(b))
    if expr.op == "!=":
        return once([left, right], lambda a, b: a.is_distinct_from(b))
    compare = COMPARE[expr.op]
    return once(
        [left, right],
        lambda a, b: and_(a.is_not(None), b.is_not(None), compare(a, b)),
    )


def arithmetic(expr: Pair, row: Row, ctx: Context) -> ColumnElement[Any]:
    left = expression(expr.left, row, ctx, "number")
    right = expression(expr.right, row, ctx, "number")
    if expr.op == "*":
        return num_out(left * right)
    if expr.op == "/":
        quotient = once(
            [left, right],
            lambda a, b: case((or_(b.is_(None), b == 0), null()), else_=a / b),
        )
        return num_out(quotient)

    def total(a: ColumnElement[Any], b: ColumnElement[Any]) -> ColumnElement[Any]:
        # An empty side counts as 0, unless both sides are empty.
        both_empty = and_(a.is_(None), b.is_(None))
        if expr.op == "+":
            added = func.coalesce(a, 0) + func.coalesce(b, 0)
        else:
            added = func.coalesce(a, 0) - func.coalesce(b, 0)
        return case((both_empty, null()), else_=added)

    return num_out(once([left, right], total))


def call(expr: Call, row: Row, ctx: Context, want: str) -> ColumnElement[Any]:
    name = expr.name
    if name == "BLANK":
        return cast(null(), SQL_TYPES[want])
    if name == "IF":
        common = unify(typeof(expr.args[1], ctx), typeof(expr.args[2], ctx)) or want
        if common == "blank":
            common = want
        return case(
            (
                expression(expr.args[0], row, ctx, "checkbox"),
                expression(expr.args[1], row, ctx, common),
            ),
            else_=expression(expr.args[2], row, ctx, common),
        )
    if name in ("AND", "OR", "NOT"):
        flags = [func.coalesce(expression(arg, row, ctx, "checkbox"), False) for arg in expr.args]
        if name == "NOT":
            return not_(flags[0])
        return and_(*flags) if name == "AND" else or_(*flags)
    if name in ("MIN", "MAX"):
        values = [expression(arg, row, ctx, want) for arg in expr.args]
        least = func.least if name == "MIN" else func.greatest
        return out_for(want, least(*values))
    if name == "ROUND":
        number = expression(expr.args[0], row, ctx, "number")
        places = whole(expression(expr.args[1], row, ctx, "number"), 0, 6)
        return num_out(func.round(number, places))
    if name == "ABS":
        return num_out(func.abs(expression(expr.args[0], row, ctx, "number")))
    if name == "LEN":
        return cast(func.char_length(expression(expr.args[0], row, ctx, "text")), Numeric(21, 6))
    if name in ("UPPER", "LOWER", "TRIM"):
        text = expression(expr.args[0], row, ctx, "text")
        shaped = {"UPPER": func.upper, "LOWER": func.lower, "TRIM": func.btrim}[name]
        return text_out(shaped(text))
    if name in ("LEFT", "RIGHT"):
        text = expression(expr.args[0], row, ctx, "text")
        count = whole(expression(expr.args[1], row, ctx, "number"), 0, TEXT_LIMIT)
        return text_out(func.left(text, count) if name == "LEFT" else func.right(text, count))
    if name == "CONTAINS":
        text = expression(expr.args[0], row, ctx, "text")
        part = expression(expr.args[1], row, ctx, "text")
        found = func.strpos(func.lower(text), func.lower(part)) > 0
        return func.coalesce(found, False)
    if name == "TODAY":
        return literal(ctx.today, Date())
    if name == "NOW":
        return literal(ctx.now, DateTime(timezone=True))
    if name == "DATEADD":
        return date_add(expr, row, ctx)
    if name == "DATEDIFF":
        return date_diff(expr, row, ctx)
    kind = "moment" if typeof(expr.args[0], ctx) == "moment" else "date"
    day = day_of(expression(expr.args[0], row, ctx, kind), kind, ctx)
    part = {"YEAR": "year", "MONTH": "month", "DAY": "day"}[name]
    return cast(extract(part, day), Numeric(21, 6))


def date_add(expr: Call, row: Row, ctx: Context) -> ColumnElement[Any]:
    kind = "moment" if typeof(expr.args[0], ctx) == "moment" else "date"
    start = expression(expr.args[0], row, ctx, kind)
    unit = expr.args[2]
    assert isinstance(unit, Text)
    step = unit.value.lower()
    limit = STEP_LIMITS[step]
    given = expression(expr.args[1], row, ctx, "number")

    def moved(begin: ColumnElement[Any], amount: ColumnElement[Any]) -> ColumnElement[Any]:
        count = whole(amount, -limit, limit)
        years, months, weeks = (0, 0, 0)
        days = count
        if step == "years":
            years, days = count, 0
        elif step == "months":
            months, days = count, 0
        elif step == "weeks":
            weeks, days = count, 0
        later = begin + func.make_interval(years, months, weeks, days)
        too_far = func.abs(amount) > limit
        if kind == "moment":
            return case((too_far, null()), else_=moment_out(later))
        return case((too_far, null()), else_=day_out(cast(later, Date())))

    return once([start, given], moved)


def date_diff(expr: Call, row: Row, ctx: Context) -> ColumnElement[Any]:
    kind = "moment" if typeof(expr.args[0], ctx) == "moment" else "date"
    start = expression(expr.args[0], row, ctx, kind)
    end = expression(expr.args[1], row, ctx, kind)
    unit = expr.args[2]
    assert isinstance(unit, Text)
    step = unit.value.lower()
    if step == "hours":
        seconds = extract("epoch", end - start)
        return func.trunc(cast(seconds, Numeric(21, 6)) / 3600)
    first, last = day_of(start, kind, ctx), day_of(end, kind, ctx)
    if step == "days":
        return cast(last - first, Numeric(21, 6))
    if step == "weeks":
        return func.trunc(cast(last - first, Numeric(21, 6)) / 7)
    span = func.age(cast(last, DateTime()), cast(first, DateTime()))
    months_between = once(
        [span],
        lambda s: cast(extract("year", s) * 12 + extract("month", s), Integer),
    )
    if step == "months":
        return cast(months_between, Numeric(21, 6))
    return func.trunc(cast(months_between, Numeric(21, 6)) / 12)
