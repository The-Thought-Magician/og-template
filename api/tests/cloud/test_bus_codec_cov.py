"""Arrays of every item constructor, containers that lie about their size, and message sections
that are not what the spec says, each refused or read as the spec gives."""

import uuid

import pytest

from app.cloud.bus.codec import (
    Array,
    CodecError,
    Described,
    Message,
    ULong,
    UShort,
    decode_message,
    decode_value,
    encode,
    encode_message,
    restamp,
    split_sections,
)


@pytest.mark.parametrize(
    ("value", "code"),
    [
        (Array([Described(ULong(0x10), 1), Described(ULong(0x10), 2)], 0x00), 0x00),
        (Array([UShort(258), UShort(1)], 0x60), 0x60),
        (Array([True, False, True], 0x56), 0x56),
        (Array([uuid.UUID(int=7)], 0x98), 0x98),
        (Array([None, None], 0x40), 0x40),
    ],
    ids=["described", "fixed-width", "booleans", "uuids", "nulls"],
)
def test_an_array_of_each_item_constructor_reads_back_as_it_was_written(
    value: Array, code: int
) -> None:
    decoded, end = decode_value(encode(value))
    assert end == len(encode(value))
    assert decoded.code == code
    assert decoded.items == value.items


def test_a_container_whose_size_runs_past_the_data_is_refused() -> None:
    with pytest.raises(CodecError):
        decode_value(b"\xc0\x09\x00")


def test_a_list_whose_items_do_not_fill_its_declared_size_is_refused() -> None:
    # A list of one uint 0 whose size says three bytes, with one byte more than the item.
    with pytest.raises(CodecError):
        decode_value(b"\xc0\x03\x01\x43\x00")


def test_a_sequence_section_that_is_not_a_list_is_refused() -> None:
    payload = encode(Described(ULong(0x76), "not a list"))
    with pytest.raises(CodecError):
        decode_message(payload)


def test_a_section_whose_descriptor_is_not_a_number_is_refused_when_cut() -> None:
    with pytest.raises(CodecError):
        split_sections(b"\x00\xa1\x01x\x40")


def test_a_header_given_to_restamp_is_merged_with_the_header_already_sent() -> None:
    payload = encode_message(Message(header={"durable": True}))
    restamped = decode_message(restamp(payload, header={"priority": 5}))
    assert restamped.header["durable"] is True
    assert restamped.header["priority"] == 5


def test_delivery_annotations_given_to_restamp_are_written_when_none_were_sent() -> None:
    payload = encode_message(Message(application={"kind": "order"}))
    restamped = decode_message(restamp(payload, delivery={"x-opt-lock": 2}))
    assert restamped.delivery_annotations == {"x-opt-lock": 2}
    assert restamped.application == {"kind": "order"}


def test_a_payload_section_that_is_not_described_is_refused_when_cut() -> None:
    with pytest.raises(CodecError):
        split_sections(b"\x40")


def test_annotations_and_properties_given_to_restamp_are_written_when_none_were_sent() -> None:
    payload = encode_message(Message(header={"durable": True}))
    restamped = decode_message(restamp(payload, annotations={"a": 1}, application={"b": 2}))
    assert restamped.annotations == {"a": 1}
    assert restamped.application == {"b": 2}
    assert restamped.header["durable"] is True
