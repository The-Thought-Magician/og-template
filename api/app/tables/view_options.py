"""What a saved view keeps, checked for its kind and for the columns of its table.

A filter is checked by compiling it, as the query route does. Sort, columns and widths are checked
against the table's columns. Nothing here reads rows, so a check stays cheap.
"""

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import TableColumn
from app.tables.filters import UNSORTED, Ctx, compile_tree
from app.tables.kinds import Scope

VIEW_KINDS = ("grid", "board", "calendar", "gallery", "chart")
CHART_KINDS = ("bar", "line", "pie", "number")
HEIGHTS = ("short", "medium", "tall")
STEPS = ("day", "week", "month", "year")
MEASURES = ("count", "filled", "empty", "sum", "average", "min", "max", "checked")
MAX_SORTS = 3
WIDTH_RANGE = range(60, 801)
DATE_KINDS = frozenset({"date", "created_at", "updated_at"})
NOT_GROUPED = frozenset({"long_text", "file", "lookup"})
# What each measure may count: None is any column.
MEASURE_KINDS: dict[str, frozenset[str] | None] = {
    "filled": None,
    "empty": None,
    "checked": frozenset({"checkbox"}),
    "sum": frozenset({"number"}),
    "average": frozenset({"number"}),
    "min": frozenset({"number"}) | DATE_KINDS,
    "max": frozenset({"number"}) | DATE_KINDS,
}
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


def bad(message: str) -> HTTPException:
    return HTTPException(422, message)


def pick(
    columns: dict[str, TableColumn],
    value: object,
    label: str,
    kinds: frozenset[str] | None = None,
) -> TableColumn:
    """The column a view names: a column of its table, of one of the kinds when they are given."""
    column = columns.get(value) if isinstance(value, str) else None
    if column is None:
        raise bad(f"Pick a column of this table for {label}.")
    if kinds is not None and column.kind not in kinds:
        raise bad(f'"{column.title}" cannot be used for {label}.')
    return column


def named_once(value: object, columns: dict[str, TableColumn], label: str) -> list[str]:
    if not isinstance(value, list):
        raise bad(f"{label.capitalize()} is a list of columns.")
    named = [str(pick(columns, item, label).id) for item in value]
    if len(set(named)) != len(named):
        raise bad(f"Name each column once in {label}.")
    return named


def widths_of(value: object, columns: dict[str, TableColumn]) -> dict[str, int]:
    if not isinstance(value, dict):
        raise bad("Widths are a column and its width for each.")
    shown: dict[str, int] = {}
    for key, width in value.items():
        column = pick(columns, key, "widths")
        if type(width) is not int or width not in WIDTH_RANGE:
            raise bad("A column is from 60 to 800 pixels wide.")
        shown[str(column.id)] = width
    return shown


def sorting(value: object, columns: dict[str, TableColumn]) -> list[dict[str, str]]:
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
        column = pick(columns, item.column, "sort")
        if column.kind in UNSORTED:
            raise bad(f'"{column.title}" cannot be sorted.')
        shown.append({"column": str(column.id), "dir": item.dir})
    return shown


async def filtered(
    session: AsyncSession, team_id: UUID, columns: list[TableColumn], node: object
) -> object:
    """Compiles the filter, as the query route does, so a bad one is refused here."""
    ctx = Ctx(
        Scope(session, team_id),
        "UTC",
        datetime.now(UTC).date(),
        {str(column.id): column for column in columns},
    )
    await compile_tree(ctx, node, 1, [0])
    return node


def grid_rules(columns: dict[str, TableColumn], raw: dict[str, Any]) -> dict[str, Any]:
    shown: dict[str, Any] = {}
    if "group" in raw:
        column = pick(columns, raw["group"], "group")
        if column.kind in NOT_GROUPED:
            raise bad(f'"{column.title}" cannot group rows.')
        shown["group"] = str(column.id)
    if "height" in raw:
        if raw["height"] not in HEIGHTS:
            raise bad("The height is short, medium or tall.")
        shown["height"] = raw["height"]
    return shown


def board_rules(columns: dict[str, TableColumn], raw: dict[str, Any]) -> dict[str, Any]:
    if "by" not in raw:
        raise bad("A board groups its cards by a choice column.")
    return {"by": str(pick(columns, raw["by"], "by", frozenset({"choice"})).id)}


def calendar_rules(columns: dict[str, TableColumn], raw: dict[str, Any]) -> dict[str, Any]:
    if "date" not in raw:
        raise bad("A calendar shows rows by a date column.")
    shown = {"date": str(pick(columns, raw["date"], "date", DATE_KINDS).id)}
    if "end" in raw:
        shown["end"] = str(pick(columns, raw["end"], "end", DATE_KINDS).id)
    return shown


def gallery_rules(columns: dict[str, TableColumn], raw: dict[str, Any]) -> dict[str, Any]:
    if "cover" not in raw:
        return {}
    return {"cover": str(pick(columns, raw["cover"], "cover", frozenset({"file"})).id)}


def chart_rules(columns: dict[str, TableColumn], raw: dict[str, Any]) -> dict[str, Any]:
    if raw.get("chart") not in CHART_KINDS:
        raise bad("A chart is bar, line, pie or number.")
    measure = raw.get("measure")
    if measure not in MEASURES:
        raise bad("Pick a measure: count, filled, empty, sum, average, min, max or checked.")
    shown: dict[str, Any] = {"chart": raw["chart"], "measure": measure}
    if measure == "count":
        if "column" in raw:
            raise bad("Count needs no column.")
    else:
        if "column" not in raw:
            raise bad(f"{measure.capitalize()} needs a column.")
        column = pick(columns, raw["column"], "the measure", MEASURE_KINDS[measure])
        shown["column"] = str(column.id)
    dated = False
    for name in ("by", "split"):
        if name in raw:
            column = pick(columns, raw[name], name)
            if column.kind in NOT_GROUPED:
                raise bad(f'"{column.title}" cannot group rows.')
            shown[name] = str(column.id)
            dated = dated or column.kind in DATE_KINDS
    if dated and "step" not in raw:
        raise bad("Pick a step for a date: day, week, month or year.")
    if "step" in raw:
        if not dated or raw["step"] not in STEPS:
            raise bad("A step is day, week, month or year, for a date column.")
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
    columns: list[TableColumn],
    kind: str,
    raw: dict[str, Any],
) -> dict[str, Any]:
    """The options a view keeps, or a 422 that says what is wrong. `columns` is in table order."""
    unknown = set(raw) - COMMON - FIELDS[kind]
    if unknown:
        raise bad(f"A {kind} view does not take {', '.join(sorted(unknown))}.")
    by_key = {str(column.id): column for column in columns}
    shown: dict[str, Any] = {}
    if "filter" in raw:
        shown["filter"] = await filtered(session, team_id, columns, raw["filter"])
    if "sort" in raw:
        shown["sort"] = sorting(raw["sort"], by_key)
    if "hidden" in raw:
        shown["hidden"] = named_once(raw["hidden"], by_key, "hidden")
        if str(columns[0].id) in shown["hidden"]:
            raise bad(NAME_HIDDEN)
    if "order" in raw:
        shown["order"] = named_once(raw["order"], by_key, "order")
    if "widths" in raw:
        shown["widths"] = widths_of(raw["widths"], by_key)
    return {**shown, **RULES[kind](by_key, raw)}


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
