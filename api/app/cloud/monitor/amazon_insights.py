"""CloudWatch Logs Insights, the `CWLI` query language: a subset, run over our own entries.

A query is commands joined by `|`: `fields`, `display`, `filter`, `stats`, `sort` and `limit`.
A `filter` takes comparisons (=, !=, <, <=, >, >=), `like "text"` or `like /regex/`, `not`, `and`,
`or` and parentheses. Fields are `@message`, `@timestamp`, `@logStream`, `@log`, the entry's own
fields, and the paths of its JSON body (`a.b`). `stats` takes count, sum, avg, min, max and
count_distinct, with `by` fields. `parse`, `dedup`, `bin`, `pattern` and the other commands are
refused as not built. A regular expression runs through patterns.Matcher, with its limits.
"""

import json
import re
from collections.abc import Callable, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.monitor import logs, patterns
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem
from app.models import CloudLogEntry, CloudLogGroup, CloudLogStream

MAX_COMMANDS = 20
MAX_DEPTH = 12
DEFAULT_LIMIT = 10_000
AGGREGATES = ("count", "sum", "avg", "min", "max", "count_distinct")
_TOKEN = re.compile(
    r'\s*(?:("(?:[^"\\]|\\.)*")|(/(?:[^/\\]|\\.)*/)|(-?\d+(?:\.\d+)?)|(!=|<=|>=|=|<|>|\(|\)|,)'
    r"|([@A-Za-z_][@A-Za-z0-9_.\-]*)|(\S))"
)


class Malformed(Problem):
    """A query that does not read. The part answers it as MalformedQueryException."""

    def __init__(self, message: str) -> None:
        super().__init__("invalid", message)


@dataclass
class Query:
    filters: list[Any] = field(default_factory=list)
    fields: list[str] | None = None
    stats: list[tuple[str, str | None, str]] = field(default_factory=list)
    by: list[str] = field(default_factory=list)
    sort: tuple[str, bool] | None = None
    limit: int = DEFAULT_LIMIT
    # Each regular expression with the field it is matched against.
    regexes: list[tuple[str, Any]] = field(default_factory=list)


def _split_commands(text: str) -> list[str]:
    """Cuts the query at each `|` that is not inside a quoted text or a /regex/."""
    parts: list[str] = []
    current: list[str] = []
    closer = ""
    index = 0
    while index < len(text):
        char = text[index]
        if closer:
            current.append(char)
            if char == "\\" and index + 1 < len(text):
                current.append(text[index + 1])
                index += 2
                continue
            if char == closer:
                closer = ""
        elif char in ('"', "/"):
            closer = char
            current.append(char)
        elif char == "|":
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
        index += 1
    parts.append("".join(current))
    return [part.strip() for part in parts]


def _tokens(text: str) -> list[tuple[str, str]]:
    """The tokens of a filter. The last alternative takes any other character, so every character
    that is not a space is a token or refused as one."""
    out: list[tuple[str, str]] = []
    kinds = ("str", "re", "num", "op", "name", "bad")
    for found in _TOKEN.finditer(text):
        # Each kind is one group, so the last group that matched is the kind of the token.
        index = found.lastindex or len(kinds)
        if kinds[index - 1] == "bad":
            raise Malformed("The query has a character it cannot read.")
        out.append((kinds[index - 1], found.group(index)))
    return out


class _Reader:
    def __init__(self, tokens: list[tuple[str, str]], regexes: list[tuple[str, Any]]) -> None:
        self.tokens = tokens
        self.at = 0
        self.regexes = regexes

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def take(self) -> tuple[str, str]:
        token = self.peek()
        if token is None:
            raise Malformed("The query ends too early.")
        self.at += 1
        return token

    def word(self, text: str) -> bool:
        token = self.peek()
        if token is not None and token[0] == "name" and token[1].lower() == text:
            self.at += 1
            return True
        return False

    def or_expr(self, depth: int) -> Any:
        if depth > MAX_DEPTH:
            raise Malformed("The filter nests too deep.")
        node = self.and_expr(depth)
        while self.word("or"):
            node = ("or", node, self.and_expr(depth))
        return node

    def and_expr(self, depth: int) -> Any:
        node = self.not_expr(depth)
        while self.word("and"):
            node = ("and", node, self.not_expr(depth))
        return node

    def not_expr(self, depth: int) -> Any:
        if self.word("not"):
            return ("not", self.not_expr(depth + 1))
        return self.primary(depth)

    def primary(self, depth: int) -> Any:
        token = self.peek()
        if token == ("op", "("):
            self.take()
            node = self.or_expr(depth + 1)
            if self.take() != ("op", ")"):
                raise Malformed("A parenthesis is not closed.")
            return node
        left = self.term()
        if self.word("not"):
            if not self.word("like"):
                raise Malformed("Expected like after not.")
            return ("not", self.like(left))
        if self.word("like"):
            return self.like(left)
        operator = self.take()
        if operator[0] != "op" or operator[1] not in ("=", "!=", "<", "<=", ">", ">="):
            raise Malformed("A comparison operator is missing.")
        return ("cmp", left, operator[1], self.term())

    def like(self, left: Any) -> Any:
        kind, text = self.take()
        if kind == "str":
            return ("like", left, text[1:-1])
        if kind == "re":
            source = text[1:-1]
            try:
                patterns.check(source)
            except Problem as error:
                raise Malformed(error.message) from None
            self.regexes.append((source, left))
            return ("regex", left, len(self.regexes) - 1)
        raise Malformed("like takes a quoted text or a /regex/.")

    def term(self) -> Any:
        kind, text = self.take()
        if kind == "str":
            return ("lit", text[1:-1])
        if kind == "num":
            return ("lit", float(text))
        if kind == "name" and text in ("true", "false"):
            return ("lit", text == "true")
        if kind == "name":
            return ("field", text)
        raise Malformed("A value or a field is missing.")


def parse(text: str) -> Query:
    """Reads a query. Raises Malformed for a query that does not read."""
    parts = _split_commands(text)
    if not parts or not parts[0]:
        raise Malformed("The query is empty.")
    if len(parts) > MAX_COMMANDS:
        raise Malformed(f"A query has at most {MAX_COMMANDS} commands.")
    query = Query()
    for part in parts:
        verb, _, rest = part.partition(" ")
        verb = verb.lower()
        if verb == "filter":
            reader = _Reader(_tokens(rest), query.regexes)
            node = reader.or_expr(0)
            if reader.peek() is not None:
                raise Malformed("The filter has text after its end.")
            query.filters.append(node)
        elif verb in ("fields", "display"):
            query.fields = [item.strip() for item in rest.split(",") if item.strip()]
        elif verb == "stats":
            _stats(rest, query)
        elif verb == "sort":
            words = rest.split()
            if not words or len(words) > 2:
                raise Malformed("sort takes a field and asc or desc.")
            query.sort = (words[0], not (len(words) == 2 and words[1].lower() == "desc"))
        elif verb == "limit":
            if not rest.strip().isdigit() or not 1 <= int(rest) <= 10_000:
                raise Malformed("limit takes a number from 1 to 10000.")
            query.limit = int(rest)
        else:
            raise Malformed(f"The command {verb!r} is not built on this server.")
    return query


_AGG = re.compile(r"^(\w+)\((\*|[@A-Za-z0-9_.\-]+)?\)(?:\s+as\s+([@A-Za-z0-9_.\-]+))?$", re.I)


def _stats(rest: str, query: Query) -> None:
    body, by_sep, by_part = rest.partition(" by ")
    for item in body.split(","):
        found = _AGG.match(item.strip())
        if found is None:
            raise Malformed("A stats item is not an aggregate such as count(*).")
        name, target, alias = found.group(1).lower(), found.group(2), found.group(3)
        if name not in AGGREGATES:
            raise Malformed(f"The aggregate {name!r} is not built on this server.")
        if name != "count" and target in (None, "*"):
            raise Malformed(f"{name} needs a field.")
        label = alias or f"{name}({target or '*'})"
        query.stats.append((name, None if target in (None, "*") else target, label))
    if by_sep:
        query.by = [item.strip() for item in by_part.split(",") if item.strip()]


def _value(node: Any, row: dict[str, Any]) -> Any:
    if node[0] == "lit":
        return node[1]
    return row.get(node[1])


def _compare(left: Any, op: str, right: Any) -> bool:
    if left is None or right is None:
        return op == "!=" and (left is None) != (right is None)
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        pair: tuple[Any, Any] = (float(left), float(right))
    else:
        pair = (str(left), str(right))
    a, b = pair
    return {"=": a == b, "!=": a != b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]


def _evaluator(
    node: Any, hits: dict[int, set[int]], index: int
) -> Callable[[dict[str, Any]], bool]:
    kind = node[0]
    if kind == "or":
        left, right = _evaluator(node[1], hits, index), _evaluator(node[2], hits, index)
        return lambda row: left(row) or right(row)
    if kind == "and":
        left, right = _evaluator(node[1], hits, index), _evaluator(node[2], hits, index)
        return lambda row: left(row) and right(row)
    if kind == "not":
        inner = _evaluator(node[1], hits, index)
        return lambda row: not inner(row)
    if kind == "cmp":
        return lambda row: _compare(_value(node[1], row), node[2], _value(node[3], row))
    if kind == "like":
        field_name, text = node[1], node[2]
        return lambda row: text in str(_value(field_name, row) or "")
    regex_id = node[2]
    return lambda row: index in hits.get(regex_id, set())


async def _regex_hits(
    matchers: Sequence[patterns.Matcher],
    query: Query,
    rows: Sequence[dict[str, Any]],
    budget: Budget,
) -> dict[int, set[int]]:
    """For each regular expression in the query, the row numbers it matches in its own field."""
    hits: dict[int, set[int]] = {}
    for regex_id, (matcher, (_, node)) in enumerate(zip(matchers, query.regexes, strict=True)):
        subjects = [str(_value(node, row) or "") for row in rows]
        flags = await matcher.matches(subjects, budget) if subjects else []
        hits[regex_id] = {number for number, flag in enumerate(flags) if flag}
    return hits


def _json_fields(body: str) -> dict[str, Any]:
    try:
        document = json.loads(body)
    except (ValueError, RecursionError):
        return {}
    out: dict[str, Any] = {}

    def walk(prefix: str, node: Any, depth: int) -> None:
        if depth > 8:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                walk(f"{prefix}.{key}" if prefix else key, value, depth + 1)
        elif not isinstance(node, list):
            out[prefix] = node

    walk("", document, 0)
    return out


def row_of(group: CloudLogGroup, entry: CloudLogEntry, stream: str) -> dict[str, Any]:
    """The fields of one entry, as a query reads them."""
    when = entry.at if entry.at.tzinfo else entry.at.replace(tzinfo=UTC)
    row: dict[str, Any] = {
        "@message": entry.body,
        "@timestamp": when.isoformat(),
        "@logStream": stream,
        "@log": group.name,
        "@ingestionTime": int(entry.received_at.timestamp() * 1000) if entry.received_at else None,
    }
    row.update(_json_fields(entry.body))
    row.update(entry.fields or {})
    return row


async def run(
    session: AsyncSession,
    groups: Sequence[CloudLogGroup],
    query: Query,
    *,
    start: datetime | None,
    end: datetime | None,
    budget: Budget,
) -> tuple[list[list[tuple[str, str]]], dict[str, float]]:
    """Runs the query over the groups' entries. Returns the result rows (as (field, value) pairs)
    and the statistics the service reports."""
    rows: list[dict[str, Any]] = []
    scanned = 0
    # One matcher process per regular expression for the whole read, closed when it ends.
    async with AsyncExitStack() as stack:
        matchers = [
            await stack.enter_async_context(patterns.Matcher(source)) for source, _ in query.regexes
        ]
        for group in groups:
            streams = await _streams(session, group)

            async def keep(
                chunk: list[CloudLogEntry],
                group: CloudLogGroup = group,
                streams: dict[int, str] = streams,
            ) -> list[bool]:
                nonlocal scanned
                scanned += len(chunk)
                built = [row_of(group, entry, streams.get(entry.stream_id, "")) for entry in chunk]
                hits = await _regex_hits(matchers, query, built, budget)
                flags: list[bool] = []
                for number, row in enumerate(built):
                    ok = all(_evaluator(node, hits, number)(row) for node in query.filters)
                    flags.append(ok)
                    if ok:
                        rows.append(row)
                return flags

            # The budget stops the read: it counts rows read and bytes kept.
            await logs.scan(session, group, keep, budget, limit=budget.rows, start=start, end=end)
    return _shape(rows, query, scanned, budget)


async def _streams(session: AsyncSession, group: CloudLogGroup) -> dict[int, str]:
    found = await session.execute(select(CloudLogStream).where(CloudLogStream.group_id == group.id))
    return {stream.id: stream.name for stream in found.scalars().all()}


def _shape(
    rows: list[dict[str, Any]], query: Query, scanned: int, budget: Budget
) -> tuple[list[list[tuple[str, str]]], dict[str, float]]:
    matched = len(rows)
    if query.stats:
        out = _aggregate(rows, query)
    else:
        if query.sort is not None:
            name, ascending = query.sort
            rows.sort(
                key=lambda row: (row.get(name) is None, str(row.get(name) or "")),
                reverse=not ascending,
            )
        wanted = query.fields or ["@timestamp", "@message"]
        out = [[(name, _text(row.get(name))) for name in wanted] for row in rows]
    out = out[: query.limit]
    stats = {
        "recordsMatched": float(matched),
        "recordsScanned": float(scanned),
        "bytesScanned": float(budget.kept),
    }
    return out, stats


def _text(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value)


def _aggregate(rows: list[dict[str, Any]], query: Query) -> list[list[tuple[str, str]]]:
    groups: dict[tuple[str, ...], list[Any]] = {}
    for row in rows:
        key = tuple(_text(row.get(name)) for name in query.by)
        if key not in groups:
            groups[key] = [_Accumulator() for _ in query.stats]
        for accumulator, (name, target, _) in zip(groups[key], query.stats, strict=True):
            accumulator.add(name, row, target)
    out: list[list[tuple[str, str]]] = []
    for key, accumulators in groups.items():
        line = list(zip(query.by, key, strict=True))
        line += [
            (label, _text(accumulator.result(name)))
            for accumulator, (name, _, label) in zip(accumulators, query.stats, strict=True)
        ]
        out.append(line)
    return out


class _Accumulator:
    def __init__(self) -> None:
        self.count = 0
        self.total = 0.0
        self.low: float | None = None
        self.high: float | None = None
        self.seen: set[str] = set()

    def add(self, name: str, row: dict[str, Any], target: str | None) -> None:
        value = row.get(target) if target is not None else None
        if name == "count":
            if target is None or value is not None:
                self.count += 1
            return
        if name == "count_distinct":
            if value is not None:
                self.seen.add(_text(value))
            return
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            self.count += 1
            self.total += float(value)
            self.low = float(value) if self.low is None else min(self.low, float(value))
            self.high = float(value) if self.high is None else max(self.high, float(value))

    def result(self, name: str) -> float | int | None:
        if name == "count":
            return self.count
        if name == "count_distinct":
            return len(self.seen)
        if name == "sum":
            return self.total
        if name == "avg":
            return self.total / self.count if self.count else None
        if name == "min":
            return self.low
        return self.high
