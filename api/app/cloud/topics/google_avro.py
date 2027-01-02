"""Avro schemas and messages, checked without a library: a schema is read from its JSON form, and
a message in JSON or binary encoding is checked against it. Nothing is generated from a schema.

A schema is compiled into small lists: `["prim", name]`, `["record", full, fields]`,
`["enum", full, symbols]`, `["fixed", full, size]`, `["array", items]`, `["map", values]`, and
`["union", branches]`. A named type can refer to itself, so a record is registered before its
fields are read. Logical types are checked as their base type: their own rules are not checked.
"""

import json
from typing import Any

PRIMITIVES = ("null", "boolean", "int", "long", "float", "double", "bytes", "string")
INT_LIMITS = {"int": (-(2**31), 2**31 - 1), "long": (-(2**63), 2**63 - 1)}
# A block of an array or map may claim any count, but a null item takes no bytes, so the count
# is capped here. A real schema with a bigger block is refused, and the docs say so.
BLOCK_MAX = 100_000
VARINT_MAX = 10


class Invalid(Exception):
    """A schema or a message that does not match. The text says what is wrong."""


def _full(name: str, space: str) -> str:
    if "." in name:
        return name
    return f"{space}.{name}" if space else name


def _name_of(schema: dict[str, Any], space: str) -> tuple[str, str]:
    """The full name and the namespace a named type gives to the types inside it."""
    name = schema.get("name")
    if not isinstance(name, str) or not name:
        raise Invalid("A named type needs a name.")
    namespace = schema.get("namespace", space)
    if "." in name:
        namespace = name.rsplit(".", 1)[0]
    full = _full(name, namespace if isinstance(namespace, str) else "")
    return full, full.rsplit(".", 1)[0] if "." in full else ""


def _register(full: str, names: dict[str, list[Any]], node: list[Any]) -> None:
    if full in names:
        raise Invalid(f"The name {full} is defined twice.")
    names[full] = node


def _compile(schema: Any, names: dict[str, list[Any]], space: str) -> list[Any]:
    if isinstance(schema, str):
        if schema in PRIMITIVES:
            return ["prim", schema]
        full = _full(schema, space)
        if full in names:
            return names[full]
        raise Invalid(f"The type {schema} is not defined.")
    if isinstance(schema, list):
        return _union(schema, names, space)
    if not isinstance(schema, dict) or "type" not in schema:
        raise Invalid("A type must be a name, a list of types, or an object with a type.")
    kind = schema["type"]
    if isinstance(kind, str) and kind in PRIMITIVES:
        return ["prim", kind]
    if kind in ("record", "error"):
        return _record(schema, names, space)
    if kind == "enum":
        return _enum(schema, names, space)
    if kind == "fixed":
        full, _ = _name_of(schema, space)
        size = schema.get("size")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise Invalid("A fixed type needs a size of zero or more.")
        node: list[Any] = ["fixed", full, size]
        _register(full, names, node)
        return node
    if kind == "array":
        return ["array", _compile(_need(schema, "items"), names, space)]
    if kind == "map":
        return ["map", _compile(_need(schema, "values"), names, space)]
    if isinstance(kind, (dict, list)):
        return _compile(kind, names, space)
    raise Invalid(f"The type {kind} is not one Avro has.")


def _need(schema: dict[str, Any], key: str) -> Any:
    if key not in schema:
        raise Invalid(f"A {schema['type']} needs {key}.")
    return schema[key]


def _record(schema: dict[str, Any], names: dict[str, list[Any]], space: str) -> list[Any]:
    full, inner = _name_of(schema, space)
    fields: list[Any] = []
    node: list[Any] = ["record", full, fields]
    _register(full, names, node)
    raw = schema.get("fields")
    if not isinstance(raw, list):
        raise Invalid("A record needs a list of fields.")
    seen: set[str] = set()
    for field in raw:
        if not isinstance(field, dict) or not isinstance(field.get("name"), str):
            raise Invalid("Each field of a record needs a name.")
        if field["name"] in seen:
            raise Invalid(f"The field {field['name']} is given twice.")
        seen.add(field["name"])
        sub = _compile(_need(field, "type"), names, inner)
        fields.append((field["name"], sub, "default" in field))
    return node


def _enum(schema: dict[str, Any], names: dict[str, list[Any]], space: str) -> list[Any]:
    full, _ = _name_of(schema, space)
    symbols = schema.get("symbols")
    if not isinstance(symbols, list) or not symbols:
        raise Invalid("An enum needs at least one symbol.")
    if len(set(symbols)) != len(symbols) or not all(isinstance(s, str) for s in symbols):
        raise Invalid("The symbols of an enum are text, and each is given once.")
    node: list[Any] = ["enum", full, symbols]
    _register(full, names, node)
    return node


def _union(schema: list[Any], names: dict[str, list[Any]], space: str) -> list[Any]:
    branches = [_compile(each, names, space) for each in schema]
    labels = [_label(each) for each in branches]
    if any(each[0] == "union" for each in branches) or len(set(labels)) != len(labels):
        raise Invalid("A union holds each type once, and not another union.")
    return ["union", branches]


def _label(node: list[Any]) -> str:
    """The name a union's JSON form gives a branch: `string`, or the full name of a named type."""
    if node[0] == "prim":
        return str(node[1])
    if node[0] in ("record", "enum", "fixed"):
        return str(node[1])
    return str(node[0])


def _memo(function: Any) -> Any:
    """Keeps the compiled schemas: a topic checks every message against the same definition."""
    cache: dict[str, Any] = {}

    def run(text: str) -> Any:
        if text not in cache:
            if len(cache) > 64:
                cache.clear()
            cache[text] = function(text)
        return cache[text]

    return run


@_memo
def parse(text: str) -> list[Any]:
    """The compiled schema of a definition. A definition that is not an Avro schema is refused."""
    try:
        schema = json.loads(text)
    except ValueError:
        raise Invalid("The schema is not valid JSON.") from None
    return _compile(schema, {}, "")


def check_json(node: list[Any], data: bytes) -> None:
    """Checks a message in Avro's JSON encoding: bytes and fixed are text of one char per byte."""
    try:
        value = json.loads(data.decode())
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Invalid("The message is not valid JSON.") from None
    _json(node, value)


def _json(node: list[Any], value: Any) -> None:
    kind = node[0]
    if kind == "prim":
        _json_prim(node[1], value)
    elif kind == "enum":
        if value not in node[2]:
            raise Invalid(f"{value!r} is not a symbol of {node[1]}.")
    elif kind == "fixed":
        if not _byte_text(value) or len(value) != node[2]:
            raise Invalid(f"A {node[1]} must be text of {node[2]} bytes.")
    elif kind == "array":
        if not isinstance(value, list):
            raise Invalid("An array must be a list.")
        for each in value:
            _json(node[1], each)
    elif kind == "map":
        if not isinstance(value, dict):
            raise Invalid("A map must be an object.")
        for each in value.values():
            _json(node[1], each)
    elif kind == "record":
        _json_record(node, value)
    else:
        _json_union(node[1], value)


def _json_prim(name: str, value: Any) -> None:
    if name == "null":
        ok = value is None
    elif name == "boolean":
        ok = isinstance(value, bool)
    elif name in INT_LIMITS:
        low, high = INT_LIMITS[name]
        ok = isinstance(value, int) and not isinstance(value, bool) and low <= value <= high
    elif name in ("float", "double"):
        ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    elif name == "bytes":
        ok = _byte_text(value)
    else:
        ok = isinstance(value, str)
    if not ok:
        raise Invalid(f"The value {value!r} is not a {name}.")


def _byte_text(value: Any) -> bool:
    return isinstance(value, str) and all(ord(char) < 256 for char in value)


def _json_record(node: list[Any], value: Any) -> None:
    if not isinstance(value, dict):
        raise Invalid(f"A {node[1]} must be an object.")
    known = {name for name, _, _ in node[2]}
    extra = set(value) - known
    if extra:
        raise Invalid(f"The field {sorted(extra)[0]} is not in {node[1]}.")
    for name, sub, has_default in node[2]:
        if name in value:
            _json(sub, value[name])
        elif not has_default:
            raise Invalid(f"The field {name} of {node[1]} is missing.")


def _json_union(branches: list[list[Any]], value: Any) -> None:
    if value is None:
        if any(b[0] == "prim" and b[1] == "null" for b in branches):
            return
        raise Invalid("A null is not in the union.")
    if not isinstance(value, dict) or len(value) != 1:
        raise Invalid("A union value is an object with one key, the type's name.")
    ((label, item),) = value.items()
    for branch in branches:
        if _label(branch) == label and not (branch[0] == "prim" and branch[1] == "null"):
            _json(branch, item)
            return
    raise Invalid(f"{label} is not a type of the union.")


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.at = 0

    def take(self, count: int) -> bytes:
        if count < 0:
            raise Invalid("A length in the message is negative.")
        if self.at + count > len(self.data):
            raise Invalid("The message ends before its schema does.")
        part = self.data[self.at : self.at + count]
        self.at += count
        return part

    def long(self) -> int:
        shift = 0
        number = 0
        for _ in range(VARINT_MAX):
            byte = self.take(1)[0]
            number |= (byte & 0x7F) << shift
            if not byte & 0x80:
                return (number >> 1) ^ -(number & 1)
            shift += 7
        raise Invalid("A number in the message is too long.")


def check_binary(node: list[Any], data: bytes) -> None:
    """Checks a message in Avro's binary encoding, which must use every byte."""
    reader = _Reader(data)
    _binary(node, reader)
    if reader.at != len(data):
        raise Invalid("The message has bytes left after its schema ends.")


def _binary(node: list[Any], r: _Reader) -> None:
    kind = node[0]
    if kind == "prim":
        _binary_prim(node[1], r)
    elif kind == "enum":
        if not 0 <= r.long() < len(node[2]):
            raise Invalid(f"The index is not a symbol of {node[1]}.")
    elif kind == "fixed":
        r.take(node[2])
    elif kind == "array":
        _blocks(r, lambda: _binary(node[1], r))
    elif kind == "map":
        _blocks(r, lambda: (_binary(["prim", "string"], r), _binary(node[1], r)))
    elif kind == "record":
        for _, sub, _ in node[2]:
            _binary(sub, r)
    else:
        index = r.long()
        if not 0 <= index < len(node[1]):
            raise Invalid("A union index is not one of its types.")
        _binary(node[1][index], r)


def _binary_prim(name: str, r: _Reader) -> None:
    if name == "null":
        return
    if name == "boolean":
        if r.take(1)[0] not in (0, 1):
            raise Invalid("A boolean is 0 or 1.")
    elif name in INT_LIMITS:
        low, high = INT_LIMITS[name]
        if not low <= r.long() <= high:
            raise Invalid(f"A {name} is out of its range.")
    elif name == "float":
        r.take(4)
    elif name == "double":
        r.take(8)
    else:
        raw = r.take(r.long())
        if name == "string":
            _text(raw)


def _text(raw: bytes) -> None:
    try:
        raw.decode()
    except UnicodeDecodeError:
        raise Invalid("A string in the message is not UTF-8.") from None


def _blocks(r: _Reader, item: Any) -> None:
    """Reads the blocks of an array or a map until the block of count zero."""
    total = 0
    while True:
        count = r.long()
        if count == 0:
            return
        if count < 0:
            count = -count
            r.long()
        total += count
        if total > BLOCK_MAX:
            raise Invalid("An array or map in the message has too many items.")
        for _ in range(count):
            item()
