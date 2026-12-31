"""An answer's query in plain words, and the draft that opens the same filter and sort as a view.

Our code writes the words from the query it ran, so what a person reads is what was counted.
"""

from typing import Any, cast

from app.models import TableColumn
from app.tables.ask_plan import AskPlan
from app.tables.reads import Context, family
from app.tables.summary import MeasureIn

OP_WORDS: dict[str, str] = {
    "is": "is",
    "is_not": "is not",
    "contains": "contains",
    "not_contains": "does not contain",
    "starts": "starts with",
    "ends": "ends with",
    "=": "is",
    "!=": "is not",
    "<": "is less than",
    "<=": "is at most",
    ">": "is more than",
    ">=": "is at least",
    "before": "is before",
    "after": "is after",
    "on_or_before": "is on or before",
    "on_or_after": "is on or after",
    "within": "is within",
    "any_of": "is any of",
    "none_of": "is none of",
    "all_of": "has all of",
    "empty": "is empty",
    "not_empty": "is not empty",
}
MEASURE_WORDS: dict[str, str] = {
    "count": "Count",
    "filled": "Filled",
    "empty": "Empty",
    "sum": "Sum",
    "average": "Average",
    "min": "Least",
    "max": "Greatest",
    "checked": "Ticked",
}
SORT_WORDS: dict[str, str] = {"asc": "ascending", "desc": "descending"}
EVERY: dict[str, Any] = {"all": []}


def value_words(column: TableColumn, value_family: str, op: str, value: object) -> str:
    if op in ("empty", "not_empty"):
        return ""
    if value_family in ("choice", "choices"):
        names = {choice["id"]: choice["name"] for choice in column.options["choices"]}
        return ", ".join(names.get(item, "a removed choice") for item in cast(list[str], value))
    if value_family in ("person", "link"):
        return f"{len(cast(list[str], value))} chosen"
    if value_family in ("date", "moment") and op == "within":
        return str(value).replace("_", " ")
    if value_family in ("text", "lookup"):
        return f'"{value}"'
    return str(value)


def condition_words(node: dict[str, Any], columns: dict[str, TableColumn], ctx: Context) -> str:
    column = columns[str(node["column"])]
    value_family = family(column, ctx)
    if value_family == "checkbox":
        return f"{column.title} is {'ticked' if node['value'] else 'not ticked'}"
    tail = value_words(column, value_family, node["op"], node.get("value"))
    return " ".join(part for part in (column.title, OP_WORDS[node["op"]], tail) if part)


def filter_words(
    node: dict[str, Any], columns: dict[str, TableColumn], ctx: Context, nested: bool = False
) -> str:
    """A filter as a sentence: groups read as all or any, and a nested group is in brackets."""
    if "all" not in node and "any" not in node:
        return condition_words(node, columns, ctx)
    key = "all" if "all" in node else "any"
    items = node[key]
    if not items:
        return "every row"
    joiner = " and " if key == "all" else " or "
    joined = joiner.join(filter_words(child, columns, ctx, nested=True) for child in items)
    return f"({joined})" if nested else joined


def measure_label(item: MeasureIn, columns: dict[str, TableColumn]) -> str:
    name = MEASURE_WORDS[item.measure]
    if item.column is None:
        return name
    return f"{name} of {columns[str(item.column)].title}"


def how_of(title: str, plan: AskPlan, columns: dict[str, TableColumn], ctx: Context) -> list[str]:
    """The query in plain lines: the table, the rows kept, the sort, the counts and the groups."""
    filter_node = EVERY if plan.filter is None else plan.filter
    lines = [f"Table: {title}.", f"Rows: {filter_words(filter_node, columns, ctx)}."]
    if plan.sort:
        sorted_by = ", then ".join(
            f"{columns[str(item.column)].title} {SORT_WORDS[item.dir]}" for item in plan.sort
        )
        lines.append(f"Sort: {sorted_by}.")
    if plan.measures or plan.by or plan.split:
        measures = plan.measures or [MeasureIn(measure="count")]
        counted = ", ".join(measure_label(item, columns) for item in measures)
        lines.append(f"Counts: {counted}.")
    if plan.by is not None:
        step = f" by {plan.step}" if plan.step else ""
        lines.append(f"Grouped by {columns[str(plan.by)].title}{step}.")
    if plan.split is not None:
        lines.append(f"Split by {columns[str(plan.split)].title}.")
    return lines


def draft_of(filter_node: dict[str, Any] | None, plan: AskPlan) -> dict[str, Any]:
    """The filter and sort as a view keeps them: a group, and the sort by column."""
    if filter_node is None:
        group: dict[str, Any] = {"all": []}
    elif "all" in filter_node or "any" in filter_node:
        group = filter_node
    else:
        group = {"all": [filter_node]}
    return {
        "filter": group,
        "sort": [{"column": str(item.column), "dir": item.dir} for item in plan.sort],
    }
