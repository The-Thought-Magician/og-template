"""The remaining scalar functions of Firestore pipelines: maps, arrays, strings and regular
expressions, timestamps, rand and is_nan. They take the values the expression gives (None when a
value is absent) and give a value, as google_pipeline_fn does for its functions.

Where the cloud's exact rule is not in the sources we read, the rule here is ours, and the
function's comment says so. Time zones other than UTC are refused, because this server keeps no
zone rules.
"""

import json
import math
import random
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from app.cloud.call import Refused
from app.cloud.data import google_values as v
from app.cloud.data.google_pipeline_base import (
    UNIT_MICROS,
    Stored,
    _body,
    _int,
    _kind,
    _same,
    _str,
    bad,
)

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# The parts a timestamp_extract call may name (UTC only).
PARTS = (
    "year",
    "month",
    "day",
    "hour",
    "minute",
    "second",
    "millisecond",
    "microsecond",
    "dayofweek",
    "dayofyear",
)
UTC_NAMES = {"UTC", "Etc/UTC", "Z"}


def _values(value: Stored) -> list[Any] | None:
    if value is None or _kind(value) != "arrayValue":
        return None
    return list(_body(value).get("values", []))


def _fields(value: Stored) -> dict[str, Any] | None:
    if value is None or _kind(value) != "mapValue":
        return None
    return dict(_body(value).get("fields", {}))


def _whole(value: Stored) -> int | None:
    if value is None or _kind(value) != "integerValue":
        return None
    number = int(_body(value))
    return number if number >= 0 else None


def _array(items: list[Any]) -> Stored:
    return {"arrayValue": {"values": items}}


def _map(fields: dict[str, Any]) -> Stored:
    return {"mapValue": {"fields": fields}}


# Maps.


def _map_set(args: list[Stored]) -> Stored:
    fields, key = _fields(args[0]), _str(args[1])
    if fields is None or key is None or len(args) != 3:
        return None
    if args[2] is None:
        fields.pop(key, None)
    else:
        fields[key] = args[2]
    return _map(fields)


def _map_remove(args: list[Stored]) -> Stored:
    fields, key = _fields(args[0]), _str(args[1])
    if fields is None or key is None:
        return None
    fields.pop(key, None)
    return _map(fields)


def _map_merge(args: list[Stored]) -> Stored:
    merged: dict[str, Any] = {}
    for arg in args:
        fields = _fields(arg)
        if fields is None:
            return None
        merged.update(fields)
    return _map(merged)


def _map_entries(args: list[Stored]) -> Stored:
    fields = _fields(args[0])
    if fields is None:
        return None
    return _array([_map({"k": {"stringValue": key}, "v": value}) for key, value in fields.items()])


# Arrays.


def _first(args: list[Stored]) -> Stored:
    items = _values(args[0])
    return items[0] if items else None


def _last(args: list[Stored]) -> Stored:
    items = _values(args[0])
    return items[-1] if items else None


def _first_n(args: list[Stored]) -> Stored:
    items, count = _values(args[0]), _whole(args[1])
    return None if items is None or count is None else _array(items[:count])


def _last_n(args: list[Stored]) -> Stored:
    items, count = _values(args[0]), _whole(args[1])
    if items is None or count is None:
        return None
    return _array(items[len(items) - count :] if count else [])


def _slice(args: list[Stored]) -> Stored:
    items, offset, length = _values(args[0]), _whole(args[1]), _whole(args[2])
    if items is None or offset is None or length is None:
        return None
    return _array(items[offset : offset + length])


def _positions(args: list[Stored], first_only: bool) -> Stored:
    items, search = _values(args[0]), args[1]
    if items is None or search is None:
        return None
    found = [i for i, item in enumerate(items) if _same(item, search) is True]
    if first_only:
        return _int(found[0] if found else -1)
    return _array([_int(i) for i in found])


def _index_of(args: list[Stored]) -> Stored:
    return _positions(args, True)


def _index_of_all(args: list[Stored]) -> Stored:
    return _positions(args, False)


# Strings and regular expressions.


def _split(args: list[Stored]) -> Stored:
    text, delimiter = _str(args[0]), _str(args[1])
    if text is None or not delimiter:
        return None
    return _array([{"stringValue": part} for part in text.split(delimiter)])


def _index_in_text(args: list[Stored]) -> Stored:
    """The character index of the first match, or -1. A byte index is not given here."""
    text, search = _str(args[0]), _str(args[1])
    if text is None or search is None:
        return None
    return _int(text.find(search))


def _compile(pattern: str) -> re.Pattern[str]:
    if len(pattern) > 1000:
        raise bad("A regular expression is at most 1,000 characters on this server.")
    try:
        return re.compile(pattern, re.DOTALL)
    except re.error:
        raise bad("A regular expression is not valid.") from None


def _regex_find(args: list[Stored]) -> Stored:
    text, pattern = _str(args[0]), _str(args[1])
    if text is None or pattern is None:
        return None
    found = _compile(pattern).search(text)
    return None if found is None else {"stringValue": found.group(0)}


def _regex_find_all(args: list[Stored]) -> Stored:
    text, pattern = _str(args[0]), _str(args[1])
    if text is None or pattern is None:
        return None
    matches = [m.group(0) for m in _compile(pattern).finditer(text) if m.group(0)]
    return _array([{"stringValue": match} for match in matches])


# Numbers and sizes.


def _is_nan(args: list[Stored]) -> Stored:
    if args[0] is None:
        return None
    return {"booleanValue": _kind(args[0]) == "doubleValue" and math.isnan(_body(args[0]))}


def _storage_size(args: list[Stored]) -> Stored:
    """An estimate: the bytes of the value as JSON. The cloud's own count is not given here."""
    if args[0] is None:
        return None
    return _int(len(json.dumps(args[0], sort_keys=True).encode()))


def _rand(args: list[Stored]) -> Stored:
    return {"doubleValue": random.random()}


# Timestamps (UTC only).


def _micros(value: Stored) -> int | None:
    if value is None or _kind(value) != "timestampValue":
        return None
    delta = v.micros_of(_body(value)) - EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def _at(micros: int) -> Stored:
    return {"timestampValue": v.time_text(EPOCH + timedelta(microseconds=micros))}


def _zone_ok(args: list[Stored], index: int) -> None:
    if len(args) > index and args[index] is not None:
        zone = _str(args[index])
        if zone not in UTC_NAMES:
            raise Refused("UNIMPLEMENTED", "Time zones other than UTC are not built here.", 501)


def _to_millis(args: list[Stored]) -> Stored:
    micros = _micros(args[0])
    return None if micros is None else _int(micros // 1_000)


def _to_seconds(args: list[Stored]) -> Stored:
    micros = _micros(args[0])
    return None if micros is None else _int(micros // 1_000_000)


def _trunc(args: list[Stored]) -> Stored:
    micros, unit = _micros(args[0]), _str(args[1])
    _zone_ok(args, 2)
    if micros is None:
        return None
    if unit not in UNIT_MICROS:
        raise bad("A granularity is microsecond, millisecond, second, minute, hour or day.")
    size = UNIT_MICROS[unit]
    return _at(micros - micros % size)


def _extract(args: list[Stored]) -> Stored:
    """The part of the UTC time. dayofweek is 1 for Sunday to 7 for Saturday (our reading of the
    client's name, not confirmed against a run)."""
    micros, part = _micros(args[0]), _str(args[1])
    _zone_ok(args, 2)
    if micros is None:
        return None
    if part not in PARTS:
        raise bad(f"A time part is one of: {', '.join(PARTS)}.")
    moment = EPOCH + timedelta(microseconds=micros)
    values = {
        "year": moment.year,
        "month": moment.month,
        "day": moment.day,
        "hour": moment.hour,
        "minute": moment.minute,
        "second": moment.second,
        "millisecond": moment.microsecond // 1_000,
        "microsecond": moment.microsecond,
        "dayofweek": (moment.weekday() + 1) % 7 + 1,
        "dayofyear": moment.timetuple().tm_yday,
    }
    return _int(values[part])


def _diff(args: list[Stored]) -> Stored:
    """end minus start, in whole units, cut toward zero (our rule, not confirmed)."""
    end, start, unit = _micros(args[0]), _micros(args[1]), _str(args[2])
    if end is None or start is None:
        return None
    if unit not in UNIT_MICROS:
        raise bad("A time unit is microsecond, millisecond, second, minute, hour or day.")
    delta = end - start
    size = UNIT_MICROS[unit]
    return _int(int(delta / size) if delta >= 0 else -(-delta // size))


EXTRA: dict[str, Any] = {
    "map_set": _map_set,
    "map_remove": _map_remove,
    "map_merge": _map_merge,
    "map_entries": _map_entries,
    "array_first": _first,
    "array_last": _last,
    "array_first_n": _first_n,
    "array_last_n": _last_n,
    "array_slice": _slice,
    "array_index_of": _index_of,
    "array_index_of_all": _index_of_all,
    "split": _split,
    "string_index_of": _index_in_text,
    "regex_find": _regex_find,
    "regex_find_all": _regex_find_all,
    "is_nan": _is_nan,
    "storage_size": _storage_size,
    "rand": _rand,
    "timestamp_to_unix_millis": _to_millis,
    "timestamp_to_unix_seconds": _to_seconds,
    "timestamp_trunc": _trunc,
    "timestamp_extract": _extract,
    "timestamp_diff": _diff,
}
