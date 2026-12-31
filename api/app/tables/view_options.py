"""What a saved view keeps, checked for its kind against the read context of its book.

A column is picked by its family (see reads.family), so a formula, a lookup or a rollup is taken
as far as its family allows, exactly as the query and summary routes take it. The grouping and
chart rules are the ones of chart_rules, shared with the summary route. A filter is checked by
compiling it, as the query route does. Nothing here reads rows, so a check stays cheap.
"""

from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import TableColumn
from app.tables.chart_rules import (
    DATE_FAMILIES,
    MEASURES,
    STEPS,
    check_group,
    check_measure,
    check_step,
)
from app.tables.filters import Ctx, compile_tree, sort_expression
from app.tables.kinds import Scope
from app.tables.reads import Context, family

VIEW_KINDS = ("grid", "board", "calendar", "gallery", "chart")
CHART_KINDS = ("bar", "line", "pie", "number")
HEIGHTS = ("short", "medium", "tall")
MAX_SORTS = 3
WIDTH_RANGE = range(60, 801)
COMMON = frozenset({"filter", "sort", "hidden", "order", "widths"})
FIELDS: dict[str, frozenset[str]] = {
    "grid": frozenset({"group", "height"}),
    "board": frozenset({"by"}),
    "calendar": frozenset({"date", "end"}),
    "gallery": frozenset({"cover"}),
    "chart": frozenset({"chart", "by", "step", "split", "measure", "column"}),
}
NAME_HIDDEN = "The first column is the name of its table. It cannot be hidden."


class ViewSort(BaseModel):
    column: str
    dir: Literal["asc", "desc"] = "asc"


@dataclass(frozen=True)
class Table:
    """A table as a view sees it: its columns by id, in table order, and the book's read context."""

    ordered: list[TableColumn]
    own: dict[str, TableColumn]
    context: Context


def bad(message: str) -> HTTPException:
    return HTTPException(422, message)


def pick(
    table: Table, value: object, label: str, families: frozenset[str] | None = None
) -> TableColumn:
    """The column a view names: a column of its table, of one of the families if given."""
    column = table.own.get(value) if isinstance(value, str) else None
    if column is None:
        raise bad(f"Pick a column of this table for {label}.")
    if families is not None and family(column, table.context) not in families:
        raise bad(f'"{column.title}" cannot be used for {label}.')
    return column


def named_once(value: object, table: Table, label: str) -> list[str]:
    if not isinstance(value, list):
        raise bad(f"{label.capitalize()} is a list of columns.")
    named = [str(pick(table, item, label).id) for item in value]
    if len(set(named)) != len(named):
        raise bad(f"Name each column once in {label}.")
    return named


def widths_of(value: object, table: Table) -> dict[str, int]:
    if not isinstance(value, dict):
        raise bad("Widths are a column and its width for each.")
    shown: dict[str, int] = {}
    for key, width in value.items():
        column = pick(table, key, "widths")
        if type(width) is not int or width not in WIDTH_RANGE:
            raise bad("A column is from 60 to 800 pixels wide.")
        shown[str(column.id)] = width
    return shown


def sorting(value: object, table: Table) -> list[dict[str, str]]:
    if not isinstance(value, list) or len(value) > MAX_SORTS:
        raise bad("Sort by at most 3 columns.")
    items: list[ViewSort] = []
    for item in value:
        try:
            items.append(ViewSort.model_validate(item))
        except ValueError:
            raise bad("A sort is a column and asc or desc.") from None
    if len({item.column for item in items}) != len(items):
        raise bad("Sort by each column once.")
    shown: list[dict[str, str]] = []
    for item in items:
        column = pick(table, item.column, "sort")
        sort_expression(column, table.context)
        shown.append({"column": str(column.id), "dir": item.dir})
    return shown


async def filtered(session: AsyncSession, team_id: UUID, table: Table, node: object) -> object:
    """Compiles the filter, as the query route does, so a bad one is refused here."""
    ctx = Ctx(Scope(session, team_id), table.context, table.own)
    await compile_tree(ctx, node, 1, [0])
    return node


def grid_rules(table: Table, raw: dict[str, Any]) -> dict[str, Any]:
    shown: dict[str, Any] = {}
    if "group" in raw:
        column = pick(table, raw["group"], "group")
        check_group(column, table.context)
        shown["group"] = str(column.id)
    if "height" in raw:
        if raw["height"] not in HEIGHTS:
            raise bad("The height is short, medium or tall.")
        shown["height"] = raw["height"]
    return shown


def board_rules(table: Table, raw: dict[str, Any]) -> dict[str, Any]:
    if "by" not in raw:
        raise bad("A board groups its cards by a choice column.")
    return {"by": str(pick(table, raw["by"], "by", frozenset({"choice"})).id)}


def calendar_rules(table: Table, raw: dict[str, Any]) -> dict[str, Any]:
    if "date" not in raw:
        raise bad("A calendar shows rows by a date column.")
    shown = {"date": str(pick(table, raw["date"], "date", DATE_FAMILIES).id)}
    if "end" in raw:
        shown["end"] = str(pick(table, raw["end"], "end", DATE_FAMILIES).id)
    return shown


def gallery_rules(table: Table, raw: dict[str, Any]) -> dict[str, Any]:
    if "cover" not in raw:
        return {}
    return {"cover": str(pick(table, raw["cover"], "cover", frozenset({"file"})).id)}


def chart_rules(table: Table, raw: dict[str, Any]) -> dict[str, Any]:
    if raw.get("chart") not in CHART_KINDS:
        raise bad("A chart is bar, line, pie or number.")
    measure = raw.get("measure")
    if measure not in MEASURES:
        raise bad("Pick a measure: count, filled, empty, sum, average, min, max or checked.")
    shown: dict[str, Any] = {"chart": raw["chart"], "measure": measure}
    column = None
    if "column" in raw:
        column = pick(table, raw["column"], "the measure")
        shown["column"] = str(column.id)
    check_measure(measure, column, table.context)
    dated = False
    for name in ("by", "split"):
        if name in raw:
            group = pick(table, raw[name], name)
            check_group(group, table.context)
            shown[name] = str(group.id)
            dated = dated or family(group, table.context) in DATE_FAMILIES
    if "step" in raw and raw["step"] not in STEPS:
        raise bad("A step is day, week, month or year.")
    check_step(raw.get("step"), dated)
    if "step" in raw:
        shown["step"] = raw["step"]
    return shown


RULES = {
    "grid": grid_rules,
    "board": board_rules,
    "calendar": calendar_rules,
    "gallery": gallery_rules,
    "chart": chart_rules,
}


async def settle_view(
    session: AsyncSession,
    team_id: UUID,
    ctx: Context,
    table_id: UUID,
    kind: str,
    raw: dict[str, Any],
) -> dict[str, Any]:
    """The options a view keeps, or a 422 that says what is wrong. `ctx` holds the book's columns
    as they will be after the change being checked."""
    unknown = set(raw) - COMMON - FIELDS[kind]
    if unknown:
        raise bad(f"A {kind} view does not take {', '.join(sorted(unknown))}.")
    ordered = sorted(
        (c for c in ctx.columns.values() if c.table_id == table_id),
        key=lambda c: (c.position, c.id),
    )
    table = Table(ordered, {str(c.id): c for c in ordered}, ctx)
    shown: dict[str, Any] = {}
    if "filter" in raw:
        shown["filter"] = await filtered(session, team_id, table, raw["filter"])
    if "sort" in raw:
        shown["sort"] = sorting(raw["sort"], table)
    if "hidden" in raw:
        shown["hidden"] = named_once(raw["hidden"], table, "hidden")
        if str(ordered[0].id) in shown["hidden"]:
            raise bad(NAME_HIDDEN)
    if "order" in raw:
        shown["order"] = named_once(raw["order"], table, "order")
    if "widths" in raw:
        shown["widths"] = widths_of(raw["widths"], table)
    return {**shown, **RULES[kind](table, raw)}


def without(options: dict[str, Any], dropped: set[str]) -> dict[str, Any]:
    """The options with the dropped columns taken out of what only shows or orders them."""
    shown = dict(options)
    for name in ("hidden", "order"):
        if name in shown:
            shown[name] = [column for column in shown[name] if column not in dropped]
    if "widths" in shown:
        shown["widths"] = {k: v for k, v in shown["widths"].items() if k not in dropped}
    if "sort" in shown:
        shown["sort"] = [item for item in shown["sort"] if item["column"] not in dropped]
    for name in ("group", "cover", "end"):
        if shown.get(name) in dropped:
            del shown[name]
    return shown


def in_view(columns: list[TableColumn], hidden: list[str], order: list[str]) -> list[TableColumn]:
    """The columns a view shows: in its order, then the table's, without the hidden ones."""
    place = {item: n for n, item in enumerate(order)}
    ordered = sorted(
        columns, key=lambda c: (place.get(str(c.id), len(place)), c.position, str(c.id))
    )
    return [column for column in ordered if str(column.id) not in hidden]
