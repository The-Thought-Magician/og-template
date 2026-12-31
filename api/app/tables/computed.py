"""Formulas, lookups and rollups: what each one reads, and the checks made before one is stored.

A formula keeps its text with column ids in braces. A lookup shows a column of the rows a link
holds; a rollup counts, adds, averages or takes the least or greatest of it. None of them holds
cells: each reads its value in the query, and no row can be written with one of their kinds.
"""

from collections.abc import Mapping
from dataclasses import replace
from typing import Any
from uuid import UUID

from sqlalchemy import Numeric, and_, cast, func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from app.models import RowLink, TableColumn, TableRow
from app.tables.computed_kinds import COMPUTED
from app.tables.formula_check import RESULTS, typeof
from app.tables.formula_parse import Expr, FormulaError, Ref, children, parse
from app.tables.formula_sql import (
    TEXT_LIMIT,
    as_text,
    expression,
    num_out,
    out_for,
    reference,
    text_kind,
)
from app.tables.kinds import KINDS, FormulaOptions, link_columns
from app.tables.reads import Context, Row, family, read

LOOKUP_SHOWN = 100
MAX_STEPS = 500
MAX_CHAIN = 100
LOOP = "leads back to itself."
TOO_LONG = f"has more than {MAX_STEPS} steps. Use fewer columns in it."
TOO_DEEP = f"leads through more than {MAX_CHAIN} columns. Use fewer of them."
USES = "uses this column."
NUMBER_ONLY = frozenset({"sum", "average"})
LOOKUP_REFUSED = frozenset({"link", "file", "lookup"})
RESULT_WORDS = "text, a number, a checkbox, a date or a moment"


class ShapeError(FormulaError):
    """A total that loops, has too many steps or is too deep. Its sentence is kept when a change
    makes it, where other failures become a refusal that a change uses the column."""


def named(title: str, sentence: str) -> str:
    """A sentence about a column, with the column's title in quotes first."""
    return f'"{title}" {sentence}'


def steps_of(expr: Expr) -> int:
    return 1 + sum(steps_of(child) for child in children(expr))


def refs_of(expr: Expr) -> list[Ref]:
    """Every column a formula names, with its place in the text."""
    found: list[Ref] = []
    stack: list[Expr] = [expr]
    while stack:
        part = stack.pop()
        if isinstance(part, Ref):
            found.append(part)
        stack.extend(children(part))
    return found


def link_in(ctx: Context, table_id: UUID, link_id: str) -> TableColumn:
    link = ctx.columns.get(link_id)
    if link is None or link.table_id != table_id or link.kind != "link":
        raise FormulaError("Pick a link column of this table.")
    return link


def target_in(ctx: Context, link: TableColumn, column_id: str) -> TableColumn:
    target = ctx.columns.get(column_id)
    if target is None or target.table_id != UUID(link.options["table"]):
        raise FormulaError("Pick a column of the linked table.")
    return target


def check_lookup(column: TableColumn, ctx: Context) -> None:
    link = link_in(ctx, column.table_id, str(column.options["link"]))
    target = target_in(ctx, link, str(column.options["column"]))
    if target.kind in LOOKUP_REFUSED:
        raise FormulaError("A lookup cannot show a link, file or lookup column.")


def check_rollup(column: TableColumn, ctx: Context) -> None:
    link = link_in(ctx, column.table_id, str(column.options["link"]))
    count = column.options["count"]
    if count == "count":
        if "column" in column.options:
            raise FormulaError("Count needs no column.")
        return
    if "column" not in column.options:
        raise FormulaError(f"{count.capitalize()} needs a column of the linked table.")
    kind_family = family(target_in(ctx, link, str(column.options["column"])), ctx)
    if count in NUMBER_ONLY and kind_family != "number":
        raise FormulaError(f"{count.capitalize()} needs numbers.")
    if count in ("min", "max") and kind_family not in ("number", "date", "moment"):
        raise FormulaError(f"{count.capitalize()} needs numbers or dates.")


def formula_tree(column: TableColumn) -> Expr:
    return parse(column.options["formula"], typed=False)


def column_parts(column: TableColumn, ctx: Context) -> list[UUID]:
    """The columns a computed column reads, so that a walk through them finds any loop."""
    if column.kind == "formula":
        return [UUID(ref.name) for ref in refs_of(formula_tree(column))]
    if column.kind == "link":
        head = min(
            (c for c in ctx.columns.values() if c.table_id == UUID(column.options["table"])),
            key=lambda c: (c.position, c.id),
            default=None,
        )
        return [] if head is None else [head.id]
    if "column" in column.options:
        return [UUID(str(column.options["column"]))]
    return []


def step_count(column: TableColumn) -> int:
    """The steps a column adds once it is put in line: a formula's own nodes, one for a lookup or
    rollup, and none for a plain column, whose reference is already a node of the formula."""
    if column.kind == "formula":
        return steps_of(formula_tree(column))
    return 1 if column.kind in ("lookup", "rollup") else 0


def walk(ctx: Context, start: TableColumn) -> None:
    """Goes through everything a column reads and refuses a loop, a total of more than MAX_STEPS
    steps, or a chain of more than MAX_CHAIN columns. Steps are counted as the walk goes."""
    steps = 0
    path: list[UUID] = []
    stack: list[tuple[UUID, int] | None] = [(start.id, 0)]
    while stack:
        item = stack.pop()
        if item is None:
            path.pop()
            continue
        column_id, depth = item
        if column_id in path:
            raise ShapeError(named(start.title, LOOP))
        column = ctx.columns[str(column_id)]
        if depth > MAX_CHAIN:
            raise ShapeError(named(start.title, TOO_DEEP))
        steps += step_count(column)
        if steps > MAX_STEPS:
            raise ShapeError(named(start.title, TOO_LONG))
        path.append(column_id)
        stack.append(None)
        stack.extend((part, depth + 1) for part in column_parts(column, ctx))


def place_of(ctx: Context, table_id: UUID, column_id: UUID) -> int:
    """The place a column is checked at: its own place when it is already in the table, else after
    the table's last column. A new column must not be taken for the first column of its table,
    which is the name that links read."""
    existing = ctx.columns.get(str(column_id))
    if existing is not None:
        return existing.position
    return 1 + max((c.position for c in ctx.columns.values() if c.table_id == table_id), default=-1)


def check_formula(
    table_id: UUID, ctx: Context, text: str, column_id: UUID, title: str
) -> tuple[str, str]:
    """Checks a formula typed with titles. Returns it with ids in braces, and its result type.

    Raises FormulaError with a sentence when it does not parse, names a column that the table does
    not have, leads back to itself, or does not fit its types. `title` is the column's own title.
    """
    tree = parse(text)
    by_title = {c.title.casefold(): c for c in ctx.columns.values() if c.table_id == table_id}
    stored = text
    for ref in sorted(refs_of(tree), key=lambda r: r.span[0], reverse=True):
        target = by_title.get(ref.name.casefold())
        if target is None:
            raise FormulaError(f"There is no column called {ref.name} in this table.")
        start, end = ref.span
        stored = f"{stored[:start]}{{{target.id}}}{stored[end:]}"
    draft = TableColumn(
        id=column_id,
        table_id=table_id,
        title=title,
        kind="formula",
        options={"formula": stored},
        position=place_of(ctx, table_id, column_id),
    )
    scoped = replace(ctx, columns={**ctx.columns, str(column_id): draft})
    walk(scoped, draft)
    result = typeof(parse(stored, typed=False), scoped)
    if result not in RESULTS:
        raise FormulaError(f"A formula must give {RESULT_WORDS}.")
    return stored, result


def check_computed(column: TableColumn, ctx: Context) -> None:
    """Raises FormulaError when a stored computed column no longer fits the columns of its book."""
    if column.kind == "formula":
        result = typeof(formula_tree(column), ctx)
        if result != column.options["result"]:
            raise FormulaError(f"The result of a formula is now {result}.")
    elif column.kind == "lookup":
        check_lookup(column, ctx)
    else:
        check_rollup(column, ctx)
    walk(ctx, column)


def check_book(ctx: Context) -> None:
    """Every computed column of a book must still fit after a change. A loop or too long a total
    raises ShapeError with its sentence; any other total that would break raises FormulaError
    saying that it uses the column that changed."""
    for column in ctx.columns.values():
        if column.kind in COMPUTED:
            try:
                check_computed(column, ctx)
            except ShapeError:
                raise
            except FormulaError:
                raise FormulaError(named(column.title, USES)) from None


def lookup_values(column: TableColumn, row: Row, ctx: Context) -> ColumnElement[Any]:
    """The text of the first LOOKUP_SHOWN values of the linked rows, in place order."""
    key, mine, other = link_columns(ctx.columns[str(column.options["link"])])
    target = ctx.columns[str(column.options["column"])]
    linked = aliased(TableRow)
    shown = as_text(reference(target, linked, ctx), text_kind(target, ctx), ctx)
    ranked = (
        select(shown.label("value"), RowLink.position.label("place"))
        .select_from(RowLink)
        .join(linked, linked.id == other)
        .where(RowLink.column_id == key, mine == row.id)
        .order_by(RowLink.position, other)
        .limit(LOOKUP_SHOWN)
        .correlate_except(RowLink, linked)
        .subquery()
    )
    return select(
        func.array_agg(aggregate_order_by(ranked.c.value, ranked.c.place))
    ).scalar_subquery()


def lookup_total(column: TableColumn, row: Row, ctx: Context) -> ColumnElement[Any]:
    """How many rows the link holds, however many the lookup shows."""
    key, mine, _ = link_columns(ctx.columns[str(column.options["link"])])
    held = select(func.count()).select_from(RowLink).where(RowLink.column_id == key, mine == row.id)
    return held.scalar_subquery()


def rollup_value(column: TableColumn, row: Row, ctx: Context) -> ColumnElement[Any]:
    """A count, a filled count, a sum, an average, or the least or greatest of the linked rows."""
    key, mine, other = link_columns(ctx.columns[str(column.options["link"])])
    linked = aliased(TableRow)
    held = and_(RowLink.column_id == key, mine == row.id)
    count = column.options["count"]
    if count == "count":
        return func.coalesce(
            select(func.count()).select_from(RowLink).where(held).scalar_subquery(), 0
        )

    def over(expr: ColumnElement[Any]) -> ColumnElement[Any]:
        query = select(expr).select_from(RowLink).join(linked, linked.id == other).where(held)
        return query.correlate_except(RowLink, linked).scalar_subquery()

    target = ctx.columns[str(column.options["column"])]
    if count == "filled":
        return func.coalesce(over(func.count(read(target, linked, ctx))), 0)
    value = reference(target, linked, ctx)
    if count == "sum":
        return num_out(func.coalesce(over(func.sum(cast(value, Numeric(21, 6)))), 0))
    if count == "average":
        return num_out(over(func.avg(cast(value, Numeric(21, 6)))))
    least_or_most = func.min(value) if count == "min" else func.max(value)
    return out_for(family(column, ctx), over(least_or_most))


def read_computed(column: TableColumn, row: Row, ctx: Context) -> ColumnElement[Any]:
    """The SQL value of a formula, lookup or rollup, as text for a lookup."""
    if column.kind == "formula":
        result = column.options["result"]
        value = expression(formula_tree(column), row, ctx, result)
        if result == "text":
            # Text that is empty is empty, as a text cell is; a text is cut to its limit.
            return func.nullif(func.left(value, TEXT_LIMIT), "")
        return value
    if column.kind == "lookup":
        return func.array_to_string(lookup_values(column, row, ctx), ", ")
    return rollup_value(column, row, ctx)


def settle(
    table_id: UUID, ctx: Context, kind: str, raw: dict[str, Any], column_id: UUID, title: str
) -> dict[str, Any]:
    """The options to store for a computed kind, after its checks. Raises ValueError if refused.
    `title` is the column's own title, as it will be stored."""
    model = KINDS[kind].options.model_validate(raw)
    if isinstance(model, FormulaOptions):
        stored, result = check_formula(table_id, ctx, model.formula, column_id, title)
        return {"formula": stored, "result": result}
    options = model.model_dump(mode="json", exclude_none=True)
    probe = TableColumn(
        id=column_id,
        table_id=table_id,
        title=title,
        kind=kind,
        options=options,
        position=place_of(ctx, table_id, column_id),
    )
    scoped = replace(ctx, columns={**ctx.columns, str(column_id): probe})
    if kind == "lookup":
        check_lookup(probe, scoped)
    else:
        check_rollup(probe, scoped)
    walk(scoped, probe)
    return options


def check_after(ctx: Context, changed: Mapping[UUID, TableColumn | None]) -> None:
    """Checks every computed column of the book as it would be after these columns change: a
    column mapped to None is removed. Raises FormulaError with the sentence for the total that
    would no longer work out, named by its title."""
    columns = dict(ctx.columns)
    for column_id, column in changed.items():
        if column is None:
            columns.pop(str(column_id), None)
        else:
            columns[str(column_id)] = column
    check_book(replace(ctx, columns=columns))


def shown_options(column: TableColumn, ctx: Context) -> dict[str, Any]:
    """The options as a person sees them: a formula's column ids are shown as their titles."""
    if column.kind != "formula":
        return column.options
    text = column.options["formula"]
    for ref in sorted(refs_of(formula_tree(column)), key=lambda r: r.span[0], reverse=True):
        target = ctx.columns.get(ref.name)
        title = target.title if target is not None else ref.name
        escaped = title.replace("\\", "\\\\").replace("}", "\\}")
        start, end = ref.span
        text = f"{text[:start]}{{{escaped}}}{text[end:]}"
    return {**column.options, "formula": text}
