"""The composite alarm rule: ALARM("x"), OK("x"), INSUFFICIENT_DATA("x"), TRUE, FALSE, NOT, AND,
OR, and parentheses. `parse_rule` reads a rule into a tree and names the alarms it uses, and
`truth` says whether the tree holds for the alarms' states."""

import re
from typing import Any

from app.cloud.monitor.common import Problem

_RULE = re.compile(
    r'\s*(?:(ALARM|OK|INSUFFICIENT_DATA)\s*\(\s*"([^"]+)"\s*\)|(TRUE|FALSE|NOT|AND|OR|\(|\)))'
)
STATE_NAMES = frozenset({"ALARM", "OK", "INSUFFICIENT_DATA"})
# Our limits, not AWS's: a rule names at most this many alarms and nests this deep, so reading the
# tree and judging it stay short.
MAX_REFS = 100
MAX_NEST = 40


def _tokens(text: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    rest = text.strip()
    position = 0
    while position < len(rest):
        found = _RULE.match(rest, position)
        if found is None:
            raise Problem("invalid", "The alarm rule does not read.")
        out.append((found.group(1), found.group(2)) if found.group(1) else ("word", found.group(3)))
        position = found.end()
    if not out:
        raise Problem("invalid", "The alarm rule does not read.")
    return out


def parse_rule(text: str) -> tuple[Any, list[str]]:
    """The tree of a composite rule, and the alarm names it refers to. The grammar:
    ALARM("x"), OK("x"), INSUFFICIENT_DATA("x"), TRUE, FALSE, NOT, AND, OR, and parentheses."""
    parsed = _tokens(text)
    refs: list[str] = []
    position = [0]
    nest = [0]

    def peek() -> tuple[str, str] | None:
        return parsed[position[0]] if position[0] < len(parsed) else None

    def take() -> tuple[str, str]:
        item = peek()
        if item is None:
            raise Problem("invalid", "The alarm rule ends too early.")
        position[0] += 1
        return item

    def unary() -> Any:
        item = take()
        if item in (("word", "NOT"), ("word", "(")):
            nest[0] += 1
            if nest[0] > MAX_NEST:
                raise Problem("invalid", "The alarm rule nests too deep.")
            if item == ("word", "NOT"):
                node: Any = ("not", unary())
            else:
                node = disjunction()
                if take() != ("word", ")"):
                    raise Problem("invalid", "A parenthesis in the alarm rule is not closed.")
            nest[0] -= 1
            return node
        if item == ("word", "TRUE"):
            return ("const", True)
        if item == ("word", "FALSE"):
            return ("const", False)
        if item[0] in STATE_NAMES:
            refs.append(item[1])
            if len(refs) > MAX_REFS:
                raise Problem("invalid", f"A rule names at most {MAX_REFS} alarms.")
            return ("ref", item[0], item[1])
        raise Problem("invalid", "The alarm rule has a word it does not know.")

    def conjunction() -> Any:
        node = unary()
        while peek() == ("word", "AND"):
            take()
            node = ("and", node, unary())
        return node

    def disjunction() -> Any:
        node = conjunction()
        while peek() == ("word", "OR"):
            take()
            node = ("or", node, conjunction())
        return node

    tree = disjunction()
    if peek() is not None:
        raise Problem("invalid", "The alarm rule has text after its end.")
    return tree, sorted(set(refs))


def truth(node: Any, states: dict[str, str]) -> bool:
    kind = node[0]
    if kind == "const":
        return node[1]
    if kind == "ref":
        return states.get(node[2]) == node[1]
    if kind == "not":
        return not truth(node[1], states)
    if kind == "and":
        return truth(node[1], states) and truth(node[2], states)
    return truth(node[1], states) or truth(node[2], states)
