"""The string, array, map, type and timestamp functions of Firestore pipelines. The core ones are in
google_pipeline_fn; both are read by the evaluator there."""

import base64
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from app.cloud.data import google_values as v
from app.cloud.data.google_pipeline_base import (
    TYPE_NAMES,
    UNIT_MICROS,
    Stored,
    _body,
    _bool,
    _int,
    _kind,
    _num,
    _same,
    _str,
    bad,
)

# Strings.


def _concat(args: list[Stored]) -> Stored:
    texts = [_str(a) for a in args]
    present = [t for t in texts if t is not None]
    if len(present) != len(texts):
        return None
    return {"stringValue": "".join(present)}


def _string_map(op: Callable[[str], str]) -> Callable[[list[Stored]], Stored]:
    def run(args: list[Stored]) -> Stored:
        text = _str(args[0])
        return None if text is None else {"stringValue": op(text)}

    return run


def _char_length(args: list[Stored]) -> Stored:
    text = _str(args[0])
    return None if text is None else _int(len(text))


def _byte_length(args: list[Stored]) -> Stored:
    if args[0] is None:
        return None
    if _kind(args[0]) == "bytesValue":
        return _int(len(base64.b64decode(_body(args[0]))))
    text = _str(args[0])
    return None if text is None else _int(len(text.encode()))


def _text_test(test: Callable[[str, str], bool]) -> Callable[[list[Stored]], Stored]:
    def run(args: list[Stored]) -> Stored:
        text, other = _str(args[0]), _str(args[1])
        return None if text is None or other is None else _bool(test(text, other))

    return run


def _like(text: str, pattern: str) -> bool:
    regex = "".join(".*" if c == "%" else "." if c == "_" else re.escape(c) for c in pattern)
    return re.fullmatch(regex, text, re.DOTALL) is not None


def _regex(text: str, pattern: str) -> bool:
    if len(pattern) > 1000:
        raise bad("A regular expression is at most 1,000 characters on this server.")
    try:
        return re.fullmatch(pattern, text, re.DOTALL) is not None
    except re.error:
        raise bad("A regular expression is not valid.") from None


def _regex_contains(text: str, pattern: str) -> bool:
    if len(pattern) > 1000:
        raise bad("A regular expression is at most 1,000 characters on this server.")
    try:
        return re.search(pattern, text, re.DOTALL) is not None
    except re.error:
        raise bad("A regular expression is not valid.") from None


def _substring(args: list[Stored]) -> Stored:
    text = _str(args[0])
    start = _num(args[1])
    if text is None or start is None:
        return None
    length = _num(args[2]) if len(args) > 2 else None
    begin = int(start)
    end = len(text) if length is None else begin + int(length)
    return {"stringValue": text[begin:end]}


def _replace(count: int) -> Callable[[list[Stored]], Stored]:
    def run(args: list[Stored]) -> Stored:
        text, find, swap = _str(args[0]), _str(args[1]), _str(args[2])
        if text is None or find is None or swap is None:
            return None
        if count == 1:
            return {"stringValue": text.replace(find, swap, 1)}
        return {"stringValue": text.replace(find, swap)}

    return run


def _split_join(args: list[Stored]) -> Stored:
    if args[0] is None or _kind(args[0]) != "arrayValue":
        return None
    parts = [_str(item) for item in _body(args[0]).get("values", [])]
    delimiter = _str(args[1])
    kept = [p for p in parts if p is not None]
    if delimiter is None or len(kept) != len(parts):
        return None
    return {"stringValue": delimiter.join(kept)}


# Arrays and maps.


def _array_values(value: Stored) -> list[Any] | None:
    if value is None or _kind(value) != "arrayValue":
        return None
    return list(_body(value).get("values", []))


def _array_contains(args: list[Stored]) -> Stored:
    items = _array_values(args[0])
    if items is None or args[1] is None:
        return None
    return _bool(any(_same(item, args[1]) for item in items))


def _array_contains_any(args: list[Stored]) -> Stored:
    items = _array_values(args[0])
    wanted = _array_values(args[1])
    if items is None or wanted is None:
        return None
    return _bool(any(_same(a, b) for a in items for b in wanted))


def _array_contains_all(args: list[Stored]) -> Stored:
    items = _array_values(args[0])
    wanted = _array_values(args[1])
    if items is None or wanted is None:
        return None
    return _bool(all(any(_same(a, b) for a in items) for b in wanted))


def _array_length(args: list[Stored]) -> Stored:
    items = _array_values(args[0])
    return None if items is None else _int(len(items))


def _array_concat(args: list[Stored]) -> Stored:
    out: list[Any] = []
    for arg in args:
        items = _array_values(arg)
        if items is None:
            return None
        out.extend(items)
    return {"arrayValue": {"values": out}}


def _array_get(args: list[Stored]) -> Stored:
    items = _array_values(args[0])
    index = _num(args[1])
    if items is None or index is None or not 0 <= int(index) < len(items):
        return None
    return items[int(index)]


def _array_reverse(args: list[Stored]) -> Stored:
    items = _array_values(args[0])
    return None if items is None else {"arrayValue": {"values": list(reversed(items))}}


def _map_get(args: list[Stored]) -> Stored:
    if args[0] is None or _kind(args[0]) != "mapValue":
        return None
    key = _str(args[1])
    if key is None:
        return None
    return _body(args[0]).get("fields", {}).get(key)


def _map_keys(args: list[Stored]) -> Stored:
    if args[0] is None or _kind(args[0]) != "mapValue":
        return None
    keys = sorted(_body(args[0]).get("fields", {}))
    return {"arrayValue": {"values": [{"stringValue": k} for k in keys]}}


def _map_values(args: list[Stored]) -> Stored:
    if args[0] is None or _kind(args[0]) != "mapValue":
        return None
    fields = _body(args[0]).get("fields", {})
    return {"arrayValue": {"values": [fields[k] for k in sorted(fields)]}}


# Types, timestamps and the document itself.


def _type_of(args: list[Stored]) -> Stored:
    if args[0] is None:
        return None
    return {"stringValue": TYPE_NAMES.get(_kind(args[0]), "unknown")}


def _is_type(args: list[Stored]) -> Stored:
    if args[0] is None or _str(args[1]) is None:
        return None
    return _bool(TYPE_NAMES.get(_kind(args[0]), "unknown") == _str(args[1]))


def _timestamp(value: Stored) -> datetime | None:
    if value is None or _kind(value) != "timestampValue":
        return None
    return v.micros_of(_body(value))


def _timestamp_add(sign: int) -> Callable[[list[Stored]], Stored]:
    def run(args: list[Stored]) -> Stored:
        moment = _timestamp(args[0])
        unit = _str(args[1])
        amount = _num(args[2])
        if moment is None or unit not in UNIT_MICROS or amount is None:
            return None
        try:
            delta = timedelta(microseconds=int(amount) * UNIT_MICROS[unit] * sign)
            return {"timestampValue": v.time_text(moment + delta)}
        except OverflowError:
            return None

    return run


def _to_micros(args: list[Stored]) -> Stored:
    moment = _timestamp(args[0])
    if moment is None:
        return None
    return _int(int((moment - datetime(1970, 1, 1, tzinfo=UTC)) / timedelta(microseconds=1)))


def _from_number(scale: int) -> Callable[[list[Stored]], Stored]:
    def run(args: list[Stored]) -> Stored:
        a = _num(args[0])
        if a is None:
            return None
        try:
            moment = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=int(a) * scale)
        except (OverflowError, ValueError):
            return None
        return {"timestampValue": v.time_text(moment)}

    return run


MORE: dict[str, Callable[..., Any]] = {
    "string_concat": _concat,
    "concat": _concat,
    "to_lower": _string_map(str.lower),
    "to_upper": _string_map(str.upper),
    "trim": _string_map(str.strip),
    "ltrim": _string_map(str.lstrip),
    "rtrim": _string_map(str.rstrip),
    "string_reverse": _string_map(lambda s: s[::-1]),
    "char_length": _char_length,
    "byte_length": _byte_length,
    "starts_with": _text_test(lambda t, s: t.startswith(s)),
    "ends_with": _text_test(lambda t, s: t.endswith(s)),
    "string_contains": _text_test(lambda t, s: s in t),
    "like": _text_test(_like),
    "regex_match": _text_test(_regex),
    "regex_contains": _text_test(_regex_contains),
    "substring": _substring,
    "string_replace_one": _replace(1),
    "string_replace_all": _replace(0),
    "join": _split_join,
    "array_contains": _array_contains,
    "array_contains_any": _array_contains_any,
    "array_contains_all": _array_contains_all,
    "array_length": _array_length,
    "array_concat": _array_concat,
    "array_get": _array_get,
    "array_reverse": _array_reverse,
    "map_get": _map_get,
    "map_keys": _map_keys,
    "map_values": _map_values,
    "type": _type_of,
    "is_type": _is_type,
    "timestamp_add": _timestamp_add(1),
    "timestamp_subtract": _timestamp_add(-1),
    "timestamp_to_unix_micros": _to_micros,
    "unix_micros_to_timestamp": _from_number(1),
    "unix_millis_to_timestamp": _from_number(1_000),
    "unix_seconds_to_timestamp": _from_number(1_000_000),
}
