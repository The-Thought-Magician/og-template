"""Avro schemas and messages, checked with no database: JSON and binary encodings, every type,
and the refusals. Binary messages are built by hand from the Avro spec. These tests have not been
run yet: the run is at the end of the list."""

import json
from typing import Any

import pytest

from app.cloud.topics import google_avro as avro


def zigzag(number: int) -> bytes:
    """A long in Avro's binary form: zigzag, then a base-128 varint."""
    value = (number << 1) ^ (number >> 63)
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def text(raw: str) -> bytes:
    data = raw.encode()
    return zigzag(len(data)) + data


def schema(value: Any) -> list[Any]:
    return avro.parse(json.dumps(value))


USER = {
    "type": "record",
    "name": "User",
    "fields": [{"name": "id", "type": "long"}, {"name": "name", "type": "string"}],
}


def test_a_json_record_is_checked_field_by_field() -> None:
    node = schema(USER)
    avro.check_json(node, b'{"id": 1, "name": "a"}')
    with pytest.raises(avro.Invalid, match="not a long"):
        avro.check_json(node, b'{"id": "x", "name": "a"}')
    with pytest.raises(avro.Invalid, match="missing"):
        avro.check_json(node, b'{"id": 1}')
    with pytest.raises(avro.Invalid, match="not in"):
        avro.check_json(node, b'{"id": 1, "name": "a", "extra": 2}')
    with pytest.raises(avro.Invalid, match="not valid JSON"):
        avro.check_json(node, b"{")
    with pytest.raises(avro.Invalid, match="not valid JSON"):
        avro.check_json(node, b"\xff")
    with pytest.raises(avro.Invalid, match="must be an object"):
        avro.check_json(node, b"[]")


def test_a_field_with_a_default_may_be_left_out() -> None:
    node = schema(
        {"type": "record", "name": "R", "fields": [{"name": "a", "type": "int", "default": 3}]}
    )
    avro.check_json(node, b"{}")


def test_json_primitives_and_their_ranges() -> None:
    cases = {
        "boolean": (b"true", b"1"),
        "int": (b"5", b"2147483648"),
        "long": (b"5", b"1.5"),
        "float": (b"1.5", b'"1.5"'),
        "double": (b"2", b"true"),
        "string": (b'"x"', b"1"),
        "bytes": (b'"\\u00ff"', b'"\\u0100"'),
        "null": (b"null", b"0"),
    }
    for name, (good, bad) in cases.items():
        node = schema(name)
        avro.check_json(node, good)
        with pytest.raises(avro.Invalid):
            avro.check_json(node, bad)


def test_json_enum_fixed_array_and_map() -> None:
    colour = schema({"type": "enum", "name": "Colour", "symbols": ["RED", "BLUE"]})
    avro.check_json(colour, b'"RED"')
    with pytest.raises(avro.Invalid, match="not a symbol"):
        avro.check_json(colour, b'"GREEN"')
    pair = schema({"type": "fixed", "name": "Pair", "size": 2})
    avro.check_json(pair, b'"ab"')
    with pytest.raises(avro.Invalid, match="bytes"):
        avro.check_json(pair, b'"abc"')
    items = schema({"type": "array", "items": "int"})
    avro.check_json(items, b"[1, 2]")
    with pytest.raises(avro.Invalid, match="must be a list"):
        avro.check_json(items, b"1")
    values = schema({"type": "map", "values": "int"})
    avro.check_json(values, b'{"a": 1}')
    with pytest.raises(avro.Invalid, match="must be an object"):
        avro.check_json(values, b"[]")
    with pytest.raises(avro.Invalid):
        avro.check_json(values, b'{"a": "x"}')


def test_json_union_takes_the_type_name_or_null() -> None:
    node = schema(["null", "string", {"type": "array", "items": "int"}])
    avro.check_json(node, b"null")
    avro.check_json(node, b'{"string": "a"}')
    avro.check_json(node, b'{"array": [1]}')
    with pytest.raises(avro.Invalid, match="not a type of the union"):
        avro.check_json(node, b'{"int": 1}')
    with pytest.raises(avro.Invalid, match="one key"):
        avro.check_json(node, b'"a"')
    with pytest.raises(avro.Invalid, match="null is not"):
        avro.check_json(schema(["string", "int"]), b"null")


def test_json_recursive_record_checks_through_its_own_name() -> None:
    node = schema(
        {
            "type": "record",
            "name": "Node",
            "fields": [{"name": "next", "type": ["null", "Node"]}],
        }
    )
    avro.check_json(node, b'{"next": {"Node": {"next": null}}}')
    with pytest.raises(avro.Invalid):
        avro.check_json(node, b'{"next": {"Node": {"next": 1}}}')


def test_binary_record_and_primitives() -> None:
    node = schema(USER)
    message = zigzag(1) + text("a")
    avro.check_binary(node, message)
    with pytest.raises(avro.Invalid, match="left after"):
        avro.check_binary(node, message + b"\x00")
    with pytest.raises(avro.Invalid, match="ends before"):
        avro.check_binary(node, message[:-1])
    with pytest.raises(avro.Invalid, match="UTF-8"):
        avro.check_binary(node, zigzag(1) + zigzag(1) + b"\xff")
    with pytest.raises(avro.Invalid, match="negative"):
        avro.check_binary(node, zigzag(1) + zigzag(-1))
    avro.check_binary(schema("boolean"), b"\x01")
    with pytest.raises(avro.Invalid, match="0 or 1"):
        avro.check_binary(schema("boolean"), b"\x02")
    avro.check_binary(schema("float"), b"\x00\x00\x80\x3f")
    avro.check_binary(schema("double"), b"\x00" * 8)
    avro.check_binary(schema("bytes"), zigzag(2) + b"ab")
    avro.check_binary(schema("null"), b"")


def test_binary_int_range_and_long_number() -> None:
    avro.check_binary(schema("int"), zigzag(2**31 - 1))
    with pytest.raises(avro.Invalid, match="out of its range"):
        avro.check_binary(schema("int"), zigzag(2**31))
    avro.check_binary(schema("long"), zigzag(2**40))
    with pytest.raises(avro.Invalid, match="too long"):
        avro.check_binary(schema("long"), b"\x80" * 10)


def test_binary_enum_fixed_union() -> None:
    colour = schema({"type": "enum", "name": "C", "symbols": ["A", "B"]})
    avro.check_binary(colour, zigzag(1))
    with pytest.raises(avro.Invalid, match="not a symbol"):
        avro.check_binary(colour, zigzag(2))
    avro.check_binary(schema({"type": "fixed", "name": "F", "size": 3}), b"abc")
    union = schema(["null", "int"])
    avro.check_binary(union, zigzag(0))
    avro.check_binary(union, zigzag(1) + zigzag(4))
    with pytest.raises(avro.Invalid, match="not one of its types"):
        avro.check_binary(union, zigzag(5))


def test_binary_arrays_and_maps_with_blocks() -> None:
    items = schema({"type": "array", "items": "int"})
    avro.check_binary(items, zigzag(2) + zigzag(1) + zigzag(2) + zigzag(0))
    # A negative count gives the block's size after it.
    avro.check_binary(items, zigzag(-1) + zigzag(2) + zigzag(1) + zigzag(0))
    values = schema({"type": "map", "values": "int"})
    avro.check_binary(values, zigzag(1) + text("a") + zigzag(1) + zigzag(0))
    with pytest.raises(avro.Invalid, match="too many items"):
        avro.check_binary(items, zigzag(avro.BLOCK_MAX + 1))
    nulls = schema({"type": "array", "items": "null"})
    avro.check_binary(nulls, zigzag(3) + zigzag(0))


def test_binary_refuses_a_message_too_long_for_its_blocks() -> None:
    with pytest.raises(avro.Invalid, match="too many items"):
        avro.check_binary(schema({"type": "array", "items": "null"}), zigzag(avro.BLOCK_MAX + 1))


def test_a_union_of_records_in_binary() -> None:
    node = schema(["null", USER])
    avro.check_binary(node, zigzag(1) + zigzag(1) + text("a"))


@pytest.mark.parametrize(
    "definition",
    [
        "not json",
        "5",
        '"Unknown"',
        '{"type": "Unknown"}',
        '{"type": 5}',
        '{"type": "fixed", "name": "F", "size": -1}',
        '{"type": "enum", "name": "E", "symbols": []}',
        '{"type": "enum", "name": "E", "symbols": ["A", "A"]}',
        '{"type": "record", "name": "R"}',
        '{"type": "record", "name": "R", "fields": [{"type": "int"}]}',
        '{"type": "record", "name": "R", "fields": '
        '[{"name": "a", "type": "int"}, {"name": "a", "type": "int"}]}',
        '{"type": "record", "fields": []}',
        '{"type": "array"}',
        '{"type": "map"}',
        '["int", "int"]',
        '["null", ["null", "int"]]',
        '["null", {"type": "array", "items": "int"}, {"type": "array", "items": "long"}]',
        '{"type": "record", "name": "R", "fields": [{"name": "a", "type": "Missing"}]}',
        '{"name": "x"}',
    ],
)
def test_a_schema_that_is_not_avro_is_refused(definition: str) -> None:
    with pytest.raises(avro.Invalid):
        avro.parse(definition)


def test_names_inherit_their_namespace() -> None:
    node = schema(
        {
            "type": "record",
            "name": "Outer",
            "namespace": "a.b",
            "fields": [
                {"name": "inner", "type": {"type": "record", "name": "Inner", "fields": []}},
                {"name": "again", "type": "Inner"},
                {"name": "dotted", "type": {"type": "fixed", "name": "x.Fx", "size": 1}},
                {"name": "ref", "type": "x.Fx"},
            ],
        }
    )
    assert node[1] == "a.b.Outer"
    assert node[2][1][1][1] == "a.b.Inner"
    assert node[2][3][1][1] == "x.Fx"
    # The reference `Inner` is the same compiled record as the definition inside `Outer`.
    assert node[2][1][1] is node[2][0][1]


def test_a_name_given_twice_is_refused() -> None:
    with pytest.raises(avro.Invalid, match="defined twice"):
        avro.parse(
            json.dumps(
                {
                    "type": "record",
                    "name": "R",
                    "fields": [
                        {"name": "a", "type": {"type": "fixed", "name": "F", "size": 1}},
                        {"name": "b", "type": {"type": "fixed", "name": "F", "size": 1}},
                    ],
                }
            )
        )


def test_the_same_schema_text_is_compiled_once() -> None:
    first = avro.parse('"int"')
    assert avro.parse('"int"') is first


def test_a_named_type_without_namespace_and_a_namespace_reference() -> None:
    node = schema(
        {
            "type": "record",
            "name": "Holder",
            "namespace": "n",
            "fields": [
                {"name": "f", "type": {"type": "enum", "name": "E", "symbols": ["X"]}},
                {"name": "g", "type": "n.E"},
            ],
        }
    )
    assert node[2][1][1][1] == "n.E"


def test_a_namespace_that_is_not_text_is_ignored() -> None:
    node = schema({"type": "fixed", "name": "Z", "namespace": 5, "size": 1})
    assert node[1] == "Z"


def test_a_name_that_is_not_text_is_refused() -> None:
    with pytest.raises(avro.Invalid, match="needs a name"):
        avro.parse('{"type": "fixed", "size": 1}')
