"""The rules a summary or a chart sets for its parts: what a group can be made by, when a date needs
a step, and what each measure may count.

The summary route and the saved views of kind chart and grid both check with these, so a view that
saves also runs in the summary route, and the other way round. Rules are said by family (see
reads.family), so a formula, a lookup or a rollup follows the family of its values.
"""

from fastapi import HTTPException

from app.models import TableColumn
from app.tables.reads import Context, family

DATE_FAMILIES = frozenset({"date", "moment"})
NUMBER_OR_DATE = frozenset({"number", "date", "moment"})
NOT_GROUPED_FAMILIES = frozenset({"file", "lookup"})
NOT_GROUPED_KINDS = frozenset({"long_text"})
MEASURES = ("count", "filled", "empty", "sum", "average", "min", "max", "checked")
STEPS = ("day", "week", "month", "year")
NO_COLUMN = "Count takes no column."
NEEDS_COLUMN = "needs a column."
STEP_NEEDED = "Pick a step for a date: day, week, month or year."
STEP_FOR_DATES = "A step is only for a date column."


def groupable(column: TableColumn, ctx: Context) -> bool:
    """A long text, a file or a lookup cannot group rows."""
    return column.kind not in NOT_GROUPED_KINDS and family(column, ctx) not in NOT_GROUPED_FAMILIES


def check_group(column: TableColumn, ctx: Context) -> None:
    if not groupable(column, ctx):
        raise HTTPException(422, f"You cannot group by {column.title}.")


def check_step(step: str | None, dated: bool) -> None:
    """A date needs a step, and only a date takes one."""
    if dated and step is None:
        raise HTTPException(422, STEP_NEEDED)
    if step is not None and not dated:
        raise HTTPException(422, STEP_FOR_DATES)


def check_measure(name: str, column: TableColumn | None, ctx: Context) -> None:
    """A count takes no column; every other measure needs one of a fitting family."""
    if name == "count":
        if column is not None:
            raise HTTPException(422, NO_COLUMN)
        return
    if column is None:
        raise HTTPException(422, f"{name} {NEEDS_COLUMN}")
    fitting = family(column, ctx)
    if name in ("sum", "average") and fitting != "number":
        raise HTTPException(422, f"{name} needs numbers, and {column.title} has none.")
    if name in ("min", "max") and fitting not in NUMBER_OR_DATE:
        raise HTTPException(422, f"{name} needs numbers or dates, not {column.title}.")
    if name == "checked" and fitting != "checkbox":
        raise HTTPException(422, f"checked needs a checkbox, and {column.title} is not one.")
