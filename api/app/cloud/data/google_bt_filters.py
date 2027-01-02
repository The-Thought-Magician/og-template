"""Bigtable row filters: a RowFilter tree, run on the cells of one row, in the JSON form.

A filter takes the cells of a row in row order (family name, then qualifier, then newest first) and
gives back the cells that pass. Regular expressions are Python's `re`, run on a pattern of at most
256 characters and is checked by monitor's `patterns` (no backreferences or lookarounds, bounded
nesting and repeats); each pattern runs in a process of its own with a time limit.
"""

import random
import re
from dataclasses import dataclass
from typing import Any

from app.cloud.call import Refused
from app.cloud.data.google_bt_numbers import whole
from app.cloud.data.google_values import b64
from app.cloud.monitor import patterns
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem

MAX_DEPTH = 20
MAX_PATTERN = patterns.MAX_PATTERN
INF = 2**63 - 1


@dataclass(frozen=True)
class Cell:
    family: str
    qualifier: bytes
    ts: int
    value: bytes
    labels: tuple[str, ...] = ()


def bad(message: str) -> Refused:
    return Refused("INVALID_ARGUMENT", message, 400)


def row_order(cells: list[Cell]) -> list[Cell]:
    """Families by name, qualifiers by bytes, then the newest cell first."""
    return sorted(cells, key=lambda c: (c.family.encode(), c.qualifier, -c.ts))


def _source(raw: Any) -> str:
    """A pattern as text. A bytes pattern is read one character per byte, as bytes match."""
    if isinstance(raw, bytes):
        text = raw.decode("latin-1")
    elif isinstance(raw, str):
        text = raw
    else:
        raise bad("A regular expression is text.")
    if len(text) > MAX_PATTERN:
        raise bad(f"A regular expression may be at most {MAX_PATTERN} characters on this server.")
    return text


async def _fullmatch(source: str, subjects: list[str], flags: int) -> list[bool]:
    """Whether the pattern matches each subject in full. It runs in monitor's pattern process,
    which is killed at its time limit, so a slow pattern cannot hold this server. A value longer
    than the monitor's subject size is refused, not cut, because a cut changes the answer."""
    if not subjects:
        return []
    if any(len(subject) > patterns.MAX_SUBJECT for subject in subjects):
        raise bad("A regular expression filter reads values of at most 4,096 characters here.")
    try:
        async with patterns.Matcher(source, whole=True, flags=flags) as matcher:
            return await matcher.matches(subjects, Budget())
    except Problem as problem:
        raise bad(problem.message) from None


async def _bytes_fullmatch(source: Any, subjects: list[bytes]) -> list[bool]:
    text = _source(source)
    # ASCII rules, as bytes have: \w and case folding touch ASCII letters only.
    texts = [item.decode("latin-1") for item in subjects]
    return await _fullmatch(text, texts, re.DOTALL | re.ASCII)


async def _text_fullmatch(source: Any, subjects: list[str]) -> list[bool]:
    return await _fullmatch(_source(source), subjects, re.DOTALL)


def _bytes_range(rng: dict[str, Any], start_key: str, end_key: str, value: bytes) -> bool:
    """Whether the value lies in the range; a missing bound is open."""
    if start_key in rng and value < b64(rng[start_key]):
        return False
    if start_key.replace("Closed", "Open") in rng and value <= b64(
        rng[start_key.replace("Closed", "Open")]
    ):
        return False
    if end_key in rng and value > b64(rng[end_key]):
        return False
    if end_key.replace("Closed", "Open") in rng and value >= b64(
        rng[end_key.replace("Closed", "Open")]
    ):
        return False
    return True


def _column_range(rng: dict[str, Any], cell: Cell) -> bool:
    if rng.get("familyName") != cell.family:
        return False
    return _bytes_range(
        rng,
        "startQualifierClosed",
        "endQualifierClosed",
        cell.qualifier,
    )


def _timestamp_range(rng: dict[str, Any], ts: int) -> bool:
    start = whole(rng.get("startTimestampMicros") or 0, "startTimestampMicros")
    end = whole(rng.get("endTimestampMicros") or INF, "endTimestampMicros")
    return start <= ts < end


def _per_column(cells: list[Cell], limit: int) -> list[Cell]:
    seen: dict[tuple[str, bytes], int] = {}
    out = []
    for cell in cells:
        key = (cell.family, cell.qualifier)
        seen[key] = seen.get(key, 0) + 1
        if seen[key] <= limit:
            out.append(cell)
    return out


def _merge(parts: list[list[Cell]]) -> list[Cell]:
    merged: dict[tuple[str, bytes, int], Cell] = {}
    for part in parts:
        for cell in part:
            merged[(cell.family, cell.qualifier, cell.ts)] = cell
    return row_order(list(merged.values()))


SIMPLE_KINDS = {
    "passAllFilter",
    "blockAllFilter",
    "rowKeyRegexFilter",
    "familyNameRegexFilter",
    "columnQualifierRegexFilter",
    "columnRangeFilter",
    "valueRegexFilter",
    "valueRangeFilter",
    "timestampRangeFilter",
    "cellsPerRowOffsetFilter",
    "cellsPerRowLimitFilter",
    "cellsPerColumnLimitFilter",
    "stripValueTransformer",
    "applyLabelTransformer",
    "rowSampleFilter",
}
KINDS = SIMPLE_KINDS | {"chain", "interleave", "condition"}


async def apply(
    flt: dict[str, Any],
    cells: list[Cell],
    row_key: bytes,
    depth: int = 0,
    rnd: random.Random | None = None,
) -> list[Cell]:
    """The cells of the row that pass the filter, in row order."""
    if depth > MAX_DEPTH:
        raise bad("A row filter may nest at most 20 levels deep.")
    known = [key for key in flt if key in KINDS or key == "sink"]
    if len(known) != 1 or len(flt) != 1:
        raise bad("A row filter holds exactly one filter.")
    kind = known[0]
    if kind == "sink":
        raise Refused("UNIMPLEMENTED", "The sink filter is not built on this server.", 501)
    body = flt[kind]
    if kind == "chain":
        out = cells
        for sub in body.get("filters", []):
            out = await apply(sub, out, row_key, depth + 1, rnd)
        return out
    if kind == "interleave":
        parts = [
            await apply(sub, cells, row_key, depth + 1, rnd) for sub in body.get("filters", [])
        ]
        return _merge(parts)
    if kind == "condition":
        chosen = body.get("predicateFilter")
        if chosen is None:
            raise bad("A condition filter has a predicate.")
        passed = await apply(chosen, cells, row_key, depth + 1, rnd)
        branch = body.get("trueFilter") if passed else body.get("falseFilter")
        return await apply(branch, cells, row_key, depth + 1, rnd) if branch else []
    return await _simple(kind, body, cells, row_key, rnd or random.Random())


async def _simple(
    kind: str, body: Any, cells: list[Cell], row_key: bytes, rnd: random.Random
) -> list[Cell]:
    if kind == "passAllFilter":
        return cells if body else []
    if kind == "blockAllFilter":
        return [] if body else cells
    if kind == "rowKeyRegexFilter":
        return cells if (await _bytes_fullmatch(b64(body), [row_key]))[0] else []
    if kind == "familyNameRegexFilter":
        keep = await _text_fullmatch(body, [c.family for c in cells])
        return [c for c, ok in zip(cells, keep, strict=True) if ok]
    if kind == "columnQualifierRegexFilter":
        keep = await _bytes_fullmatch(b64(body), [c.qualifier for c in cells])
        return [c for c, ok in zip(cells, keep, strict=True) if ok]
    if kind == "columnRangeFilter":
        return [c for c in cells if _column_range(body, c)]
    if kind == "valueRegexFilter":
        keep = await _bytes_fullmatch(b64(body), [c.value for c in cells])
        return [c for c, ok in zip(cells, keep, strict=True) if ok]
    if kind == "valueRangeFilter":
        return [
            c for c in cells if _bytes_range(body, "startValueClosed", "endValueClosed", c.value)
        ]
    if kind == "timestampRangeFilter":
        return [c for c in cells if _timestamp_range(body, c.ts)]
    if kind == "cellsPerRowOffsetFilter":
        return cells[whole(body, "cellsPerRowOffsetFilter") :]
    if kind == "cellsPerRowLimitFilter":
        return cells[: whole(body, "cellsPerRowLimitFilter")]
    if kind == "cellsPerColumnLimitFilter":
        return _per_column(cells, whole(body, "cellsPerColumnLimitFilter"))
    if kind == "stripValueTransformer":
        return [Cell(c.family, c.qualifier, c.ts, b"", c.labels) for c in cells] if body else cells
    if kind == "applyLabelTransformer":
        return [Cell(c.family, c.qualifier, c.ts, c.value, (*c.labels, body)) for c in cells]
    probability = float(body)
    if not 0 < probability < 1:
        raise bad("A row sample probability is more than 0 and less than 1.")
    return cells if rnd.random() < probability else []
