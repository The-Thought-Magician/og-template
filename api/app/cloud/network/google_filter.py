"""The `filter` of a list call, read to a tree and run on the rows. Only terms joined by AND, each
`field eq value` or `field ne value` (`=` and `!=` too), where the field may be dotted, as
`labels.env`. Nothing is evaluated: the text is split with a pattern and compared as a string.
Other operators (regular expressions, OR, parentheses) are refused with a plain sentence."""

import re
from collections.abc import Callable
from typing import Any

from app.cloud.network.google_values import invalid, not_built

MAX_LENGTH = 512
MAX_TERMS = 16
TERM = re.compile(
    r'^\s*([A-Za-z_][A-Za-z0-9_.]{0,127})\s*(eq|ne|=|!=)\s*("([^"\\]{0,256})"|([^\s"()]{1,256}))\s*$',
    re.IGNORECASE,
)
Row = dict[str, Any]
Predicate = Callable[[Row], bool]


def _field(row: Row, path: str) -> Any:
    value: Any = row
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def _term(text: str) -> Predicate:
    match = TERM.match(text)
    if match is None:
        if re.search(r"\s~|\sOR\s|[()]", text, re.IGNORECASE):
            raise not_built("Regular expressions, OR and brackets in a filter are not run here.")
        raise invalid("The filter must be terms like `name eq value` joined with AND.")
    field, op = match.group(1), match.group(2).lower()
    wanted = match.group(4) if match.group(4) is not None else match.group(5)
    negate = op in ("ne", "!=")

    def test(row: Row) -> bool:
        value = _field(row, field)
        same = value is not None and str(value) == wanted
        return (not same) if negate else same

    return test


def parse(expression: str | None) -> Predicate | None:
    """The predicate of a filter, or None when there is no filter."""
    if not expression:
        return None
    if len(expression) > MAX_LENGTH:
        raise invalid("The filter is too long.")
    terms = re.split(r"\s+AND\s+", expression.strip(), flags=re.IGNORECASE)
    if len(terms) > MAX_TERMS:
        raise invalid("The filter has too many terms.")
    tests = [_term(term) for term in terms]

    def keep(row: Row) -> bool:
        return all(test(row) for test in tests)

    return keep
