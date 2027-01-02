"""The AMQP 1.0 types: byte examples from the type table, round trips, and refusals."""

import struct
import uuid

import pytest

from app.cloud.bus.codec import (
    Array,
    CodecError,
    Described,
    Message,
    Opaque,
    Symbol,
    Timestamp,
    UByte,
    UInt,
    ULong,
    UShort,
    decode_all,
    decode_message,
    decode_value,
    encode,
    encode_message,
    restamp,
    split_sections,
)


@pytest.mark.parametrize(
    ("value", "data"),
    [
        (None, b"\x40"),
        (True, b"\x41"),
        (False, b"\x42"),
        (UInt(0), b"\x43"),
        (ULong(0), b"\x44"),
        ([], b"\x45"),
        (UInt(255), b"\x52\xff"),
        (UInt(256), b"\x70\x00\x00\x01\x00"),
        (ULong(255), b"\x53\xff"),
        (UByte(7), b"\x50\x07"),
        (UShort(258), b"\x60\x01\x02"),
        ("a", b"\xa1\x01a"),
        (Symbol("apache"), b"\xa3\x06apache"),
        (b"\x00\x01", b"\xa0\x02\x00\x01"),
        (["a"], b"\xc0\x04\x01\xa1\x01a"),
        ({"a": UInt(1)}, b"\xc1\x06\x02\xa1\x01a\x52\x01"),
        (Described(ULong(0x10), []), b"\x00\x53\x10\x45"),
        (Array([Symbol("a")], 0xA3), b"\xe0\x04\x01\xa3\x01a"),
        (-1, b"\x71\xff\xff\xff\xff"),
        (2**40, b"\x81\x00\x00\x01\x00\x00\x00\x00\x00"),
        (Timestamp(1), b"\x83\x00\x00\x00\x00\x00\x00\x00\x01"),
        (1.5, b"\x82\x3f\xf8\x00\x00\x00\x00\x00\x00"),
    ],
)
def test_spec_examples_encode_and_decode(value: object, data: bytes) -> None:
    assert encode(value) == data
    decoded, end = decode_value(data)
    assert end == len(data)
    assert decoded == value


def test_the_wrapper_types_come_back_as_they_went_in() -> None:
    assert type(decode_value(encode(UInt(5)))[0]) is UInt
    assert type(decode_value(encode(ULong(2**40)))[0]) is ULong
    assert type(decode_value(encode(Symbol("x")))[0]) is Symbol
    assert type(decode_value(encode(Timestamp(9)))[0]) is Timestamp


def test_small_and_big_numbers_and_text_round_trip() -> None:
    assert decode_value(encode(UInt(300)))[0] == 300
    assert decode_value(encode(ULong(2**40)))[0] == 2**40
    assert decode_value(encode(-3))[0] == -3
    assert decode_value(b"\x54\xff")[0] == -1
    assert decode_value(b"\x56\x01")[0] is True
    assert decode_value(encode("x" * 300))[0] == "x" * 300
    assert decode_value(encode(b"y" * 300))[0] == b"y" * 300


def test_a_long_list_uses_the_wide_constructor() -> None:
    items = [UInt(1)] * 300
    data = encode(items)
    assert data[0] == 0xD0
    assert decode_value(data)[0] == items


def test_uuid_and_opaque_values_round_trip() -> None:
    token = uuid.UUID(int=12345)
    assert decode_value(encode(token))[0] == token
    decimal = Opaque(0x74, b"\x01\x02\x03\x04")
    assert decode_value(encode(decimal))[0] == decimal


def test_a_described_value_keeps_its_descriptor() -> None:
    value = Described(ULong(0x75), b"data")
    assert decode_value(encode(value))[0] == value


def test_decode_all_reads_values_one_after_another() -> None:
    assert decode_all(b"\x40\x41\x42") == [None, True, False]


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\xa1\x05ab",
        b"\xff",
        b"\xc1\x02\x01\x40",
        b"\xc1\x03\x02\x45\x40",
        b"\xa1\x01\xff",
        b"\xe0\x02\x01\x20",
    ],
)
def test_broken_data_is_refused(data: bytes) -> None:
    with pytest.raises(CodecError):
        decode_value(data)


def test_nesting_past_the_limit_is_refused() -> None:
    value: list = []
    for _ in range(40):
        value = [value]
    with pytest.raises(CodecError, match="nested too deep"):
        decode_value(encode(value))


def test_a_value_that_cannot_be_sent_is_refused() -> None:
    with pytest.raises(CodecError):
        encode(object())
    with pytest.raises(CodecError):
        encode(Array([1], 0x20))


def test_a_message_round_trips_its_sections() -> None:
    message = Message(
        header={"ttl": UInt(60000), "durable": True},
        properties={"message-id": "m1", "correlation-id": "c1"},
        application={"operation": "peek"},
        data=[b"first", b"second"],
    )
    decoded = decode_message(encode_message(message))
    assert decoded.header == {"ttl": UInt(60000), "durable": True}
    assert decoded.properties == {"message-id": "m1", "correlation-id": "c1"}
    assert decoded.application == {"operation": "peek"}
    assert decoded.data == [b"first", b"second"]
    assert decoded.value is None


def test_an_amqp_value_body_round_trips() -> None:
    decoded = decode_message(encode_message(Message(value={"status-code": UInt(200)})))
    assert decoded.value == {"status-code": UInt(200)}


def test_an_empty_message_is_empty_bytes() -> None:
    assert encode_message(Message()) == b""
    assert decode_message(b"") == Message()


@pytest.mark.parametrize(
    "section",
    [
        b"\x40",
        encode(Described(ULong(0x75), "not binary")),
        encode(Described(ULong(0x99), [])),
        encode(Described(Symbol("named"), [])),
        encode(Described(ULong(0x74), [1])),
        encode(Described(ULong(0x73), [None] * 14)),
    ],
)
def test_a_bad_message_section_is_refused(section: bytes) -> None:
    with pytest.raises(CodecError):
        decode_message(section)


def test_a_sequence_section_is_kept_and_sent_back_as_a_sequence() -> None:
    section = encode(Described(ULong(0x76), [UInt(1)]))
    message = decode_message(section)
    assert message.sequence == [UInt(1)]
    assert message.value is None
    assert encode_message(message) == section


def test_the_footer_and_annotation_sections_are_read() -> None:
    data = (
        encode(Described(ULong(0x71), {"d": 1}))
        + encode(Described(ULong(0x72), {"a": 2}))
        + encode(Described(ULong(0x78), {"f": 3}))
    )
    message = decode_message(data)
    assert message.delivery_annotations == {"d": 1}
    assert message.annotations == {"a": 2}
    assert message.footer == {"f": 3}


def test_the_struct_layout_of_a_float_is_big_endian() -> None:
    assert encode(2.0) == b"\x82" + struct.pack(">d", 2.0)


def test_a_number_too_big_for_its_type_is_refused_not_passed_on() -> None:
    with pytest.raises(CodecError):
        encode(2**63)
    with pytest.raises(CodecError):
        encode(UByte(300))
    with pytest.raises(CodecError):
        encode(UInt(-1))


def test_a_symbol_or_text_that_cannot_be_encoded_is_refused() -> None:
    with pytest.raises(CodecError):
        encode(Symbol("caf\u00e9"))
    with pytest.raises(CodecError):
        encode("\ud800")


def _section(code: int, body: bytes, count: int) -> bytes:
    """A described map written by hand, so its entries keep exactly the bytes given."""
    inner = bytes([count]) + body
    return b"\x00" + encode(ULong(code)) + b"\xc1" + bytes([len(inner)]) + inner


def test_restamp_keeps_the_bytes_of_entries_it_does_not_change() -> None:
    # A float32 and a small long are not what the decoder would write back: they must stay as sent.
    body = encode("f") + b"\x72" + struct.pack(">f", 1.5) + encode("n") + b"\x55\x05"
    payload = _section(0x74, body, 4) + encode(Described(ULong(0x77), "x"))
    out = restamp(payload, application={"k": "new"})
    application = dict(split_sections(out))[0x74]
    assert b"\x72" + struct.pack(">f", 1.5) in application
    assert b"\x55\x05" in application
    assert decode_message(application).application == {"f": 1.5, "n": 5, "k": "new"}
    assert dict(split_sections(out))[0x77] == encode(Described(ULong(0x77), "x"))


def test_restamp_replaces_a_named_entry_and_keeps_its_place() -> None:
    body = encode("a") + encode("old") + encode("b") + b"\x42"
    payload = _section(0x74, body, 4)
    application = dict(split_sections(restamp(payload, application={"a": "new"})))[0x74]
    assert decode_message(application).application == {"a": "new", "b": False}
    assert application.index(encode("a")) < application.index(encode("b"))


def test_restamp_refuses_an_application_section_that_is_not_a_map() -> None:
    payload = b"\x00" + encode(ULong(0x74)) + encode([1])
    with pytest.raises(CodecError):
        restamp(payload, application={"k": 1})
