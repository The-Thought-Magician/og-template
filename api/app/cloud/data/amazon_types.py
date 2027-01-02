"""DynamoDB's attribute values: checks of the wire shape, numbers, sizes, key text and ordering.

A value is the JSON object DynamoDB sends, with exactly one key: {"S": "x"}, {"N": "1.5"},
{"B": "<base64>"}, {"SS": [...]}, {"M": {...}}, {"L": [...]}, {"NULL": true} or {"BOOL": true}.
Numbers are kept as text and compared as decimals, so 10 sorts after 9 as DynamoDB sorts it.
"""

import base64
import binascii
import decimal
import re
from decimal import Decimal
from typing import Any

from app.cloud.call import Refused

Value = dict[str, Any]
Item = dict[str, Value]
MAX_ITEM = 400 * 1024
MAX_NESTING = 32
MAX_NAME_BYTES = 64 * 1024
MAX_PARTITION_BYTES = 2048
MAX_SORT_BYTES = 1024
# DynamoDB keeps 38 significant digits and exponents from -130 to 125.
DIGITS = 38
NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")
SETS = {"SS": "S", "NS": "N", "BS": "B"}


def invalid(message: str) -> Refused:
    return Refused("ValidationException", message, 400)


def _without_trailing_zeros(number: Decimal) -> Decimal:
    """The number with its trailing zeros dropped, with every digit kept: normalize() alone rounds
    to the default context's 28 digits, so a longer number would look shorter than it is."""
    return number.normalize(decimal.Context(prec=len(number.as_tuple().digits)))


def decode_number(text: object) -> Decimal:
    """A number as DynamoDB takes it: text of up to 38 significant digits in range."""
    if not isinstance(text, str) or NUMBER.fullmatch(text) is None:
        raise invalid("The parameter must be a number in a valid format.")
    # The pattern takes only finite digits, so the text always reads as a Decimal.
    number = Decimal(text)
    if number == 0:
        return Decimal(0)
    digits = _without_trailing_zeros(number).as_tuple()
    significant = len(digits.digits)
    exponent = number.adjusted()
    if significant > DIGITS:
        raise invalid("Attempting to store more than 38 significant digits in a Number.")
    if exponent > 125 or exponent < -130:
        raise invalid(
            "Number overflow. Attempting to store a number with magnitude larger "
            "than supported range."
        )
    return number


def canonical_number(number: Decimal) -> str:
    """One text for each number, so that 1, 1.0 and 1.00 are one key."""
    if number == 0:
        return "0"
    return format(_without_trailing_zeros(number), "f")


def check_value(value: object, depth: int = 0) -> Value:
    """Returns the value as given when its shape is right; refuses anything else."""
    if depth > MAX_NESTING:
        raise invalid("Nesting levels have exceeded supported limits.")
    if not isinstance(value, dict) or len(value) != 1:
        raise invalid(
            "Supplied AttributeValue is empty, must contain exactly one of the supported datatypes."
        )
    ((kind, body),) = value.items()
    if kind == "S":
        if not isinstance(body, str):
            raise invalid("Supplied AttributeValue is not valid.")
    elif kind == "N":
        decode_number(body)
    elif kind == "B":
        _decode_blob(body)
    elif kind in SETS:
        _check_set(kind, body)
    elif kind == "M":
        if not isinstance(body, dict):
            raise invalid("Supplied AttributeValue is not valid.")
        for name, inner in body.items():
            _check_name(name)
            check_value(inner, depth + 1)
    elif kind == "L":
        if not isinstance(body, list):
            raise invalid("Supplied AttributeValue is not valid.")
        for inner in body:
            check_value(inner, depth + 1)
    elif kind == "NULL":
        if body is not True:
            raise invalid("Null attribute value types must have the value of true.")
    elif kind == "BOOL":
        if not isinstance(body, bool):
            raise invalid("Supplied AttributeValue is not valid.")
    else:
        raise invalid(
            "Supplied AttributeValue has more than one datatypes set, must contain "
            "exactly one of the supported datatypes."
        )
    return value


def _check_name(name: object) -> None:
    if not isinstance(name, str):
        raise invalid("Supplied AttributeValue is not valid.")
    if len(name.encode()) > MAX_NAME_BYTES:
        raise invalid("The attribute name is too long.")


def _decode_blob(body: object) -> bytes:
    if not isinstance(body, str):
        raise invalid("Supplied AttributeValue is not valid.")
    try:
        return base64.b64decode(body, validate=True)
    except (binascii.Error, ValueError):
        raise invalid("Supplied AttributeValue is not valid.") from None


def _check_set(kind: str, body: object) -> None:
    if not isinstance(body, list) or not body:
        raise invalid("An string set may not be empty. Use NULL instead.")
    member = SETS[kind]
    seen: set[str] = set()
    for item in body:
        if member == "S" and not isinstance(item, str):
            raise invalid("Supplied AttributeValue is not valid.")
        if member == "N":
            seen.add(canonical_number(decode_number(item)))
            continue
        if member == "B":
            seen.add(base64.b64encode(_decode_blob(item)).decode())
            continue
        seen.add(item)
    if len(seen) != len(body):
        raise invalid("Input collection contains duplicates.")


def check_item(item: object) -> Item:
    """An item: a map of names to checked values, within the item size."""
    if not isinstance(item, dict):
        raise invalid("Supplied AttributeValue is not valid.")
    for name, value in item.items():
        _check_name(name)
        check_value(value)
    if item_size(item) > MAX_ITEM:
        raise Refused("ValidationException", "Item size has exceeded the maximum allowed size", 400)
    return item


def value_size(value: Value) -> int:
    """The size DynamoDB counts for a value, by the sizing rules as we know them (not confirmed
    against the cloud's own counts)."""
    ((kind, body),) = value.items()
    if kind == "S":
        return len(body.encode())
    if kind == "N":
        digits = len(canonical_number(decode_number(body)).replace("-", "").replace(".", ""))
        return (digits + 1) // 2 + 1
    if kind == "B":
        return len(_decode_blob(body))
    if kind in SETS:
        return sum(value_size({SETS[kind]: item}) for item in body)
    if kind == "M":
        return 3 + sum(len(name.encode()) + value_size(inner) + 1 for name, inner in body.items())
    if kind == "L":
        return 3 + sum(value_size(inner) + 1 for inner in body)
    return 1


def item_size(item: Item) -> int:
    return sum(len(name.encode()) + value_size(value) for name, value in item.items())


def key_text(value: Value) -> str:
    """The text of a key value, used for equal-key checks. Its kind is fixed per table."""
    ((kind, body),) = value.items()
    if kind == "N":
        return canonical_number(decode_number(body))
    if kind == "B":
        return base64.b64encode(_decode_blob(body)).decode()
    return body


def key_bytes(value: Value) -> int:
    ((kind, body),) = value.items()
    if kind == "N":
        return len(canonical_number(decode_number(body)).encode())
    if kind == "B":
        return len(_decode_blob(body))
    return len(body.encode())


def typed_sort_columns(value: Value | None) -> dict[str, Any]:
    """The typed columns a sort key is stored in, so the database sorts it as DynamoDB does."""
    columns: dict[str, Any] = {"rk_s": None, "rk_n": None, "rk_b": None}
    if value is None:
        return columns
    ((kind, body),) = value.items()
    if kind == "S":
        columns["rk_s"] = body
    elif kind == "N":
        columns["rk_n"] = decode_number(body)
    elif kind == "B":
        columns["rk_b"] = _decode_blob(body)
    return columns


def compare(left: Value, right: Value) -> int:
    """Orders two values of one kind. A different kind is not comparable, and the caller
    treats that as a false condition."""
    ((lk, lb),) = left.items()
    ((rk, rb),) = right.items()
    if lk != rk:
        raise TypeError("kinds differ")
    if lk == "N":
        a, b = decode_number(lb), decode_number(rb)
        return (a > b) - (a < b)
    if lk == "B":
        blob_a, blob_b = _decode_blob(lb), _decode_blob(rb)
        return (blob_a > blob_b) - (blob_a < blob_b)
    if lk == "S":
        text_a, text_b = lb.encode(), rb.encode()
        return (text_a > text_b) - (text_a < text_b)
    raise TypeError("kind has no order")


def equal(left: Value, right: Value) -> bool:
    """Equal values, with numbers and blobs compared by value and sets and maps by their members."""
    ((lk, lb),) = left.items()
    ((rk, rb),) = right.items()
    if lk != rk:
        return False
    if lk == "N":
        return decode_number(lb) == decode_number(rb)
    if lk == "B":
        return _decode_blob(lb) == _decode_blob(rb)
    if lk in SETS:
        return _set_members(lk, lb) == _set_members(rk, rb)
    if lk == "L":
        return len(lb) == len(rb) and all(equal(a, b) for a, b in zip(lb, rb, strict=True))
    if lk == "M":
        return lb.keys() == rb.keys() and all(equal(lb[k], rb[k]) for k in lb)
    return lb == rb


def decode_blob(body: object) -> bytes:
    """A binary value's bytes, for code outside this module."""
    return _decode_blob(body)


def _set_members(kind: str, body: list[Any]) -> set[str]:
    member = SETS[kind]
    if member == "N":
        return {canonical_number(decode_number(item)) for item in body}
    if member == "B":
        return {base64.b64encode(_decode_blob(item)).decode() for item in body}
    return set(body)
