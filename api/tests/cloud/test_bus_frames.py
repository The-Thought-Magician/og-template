"""AMQP 1.0 frames: the header, the performatives, their defaults, and the refused frames."""

import struct
from typing import Any

import pytest

from app.cloud.bus.codec import Array, Described, Symbol, UInt, ULong, encode
from app.cloud.bus.frames import (
    FRAME_AMQP,
    FRAME_SASL,
    HEADER_AMQP,
    HEADER_SASL,
    MAX_FRAME_BYTES,
    SOURCE,
    TARGET,
    FrameError,
    Performative,
    decode_frame,
    encode_frame,
    encode_performative,
    frame_size,
    sasl_mechanisms,
    terminus,
)


def fields_of(data: bytes) -> dict[str, Any]:
    """The fields of the one performative in `data`."""
    performative = decode_frame(data).performative
    assert performative is not None
    return performative.fields


def test_the_headers_are_the_spec_octets() -> None:
    assert HEADER_AMQP == b"AMQP\x00\x01\x00\x00"
    assert HEADER_SASL == b"AMQP\x03\x01\x00\x00"


def test_an_empty_frame_is_the_heartbeat_from_the_spec() -> None:
    assert encode_frame(0) == b"\x00\x00\x00\x08\x02\x00\x00\x00"
    frame = decode_frame(b"\x00\x00\x00\x08\x02\x00\x00\x00")
    assert frame.performative is None
    assert frame.channel == 0
    assert frame.kind == FRAME_AMQP


def test_a_transfer_keeps_its_payload_and_takes_the_defaults() -> None:
    performative = Performative(
        "transfer", {"handle": UInt(0), "delivery_id": UInt(1), "delivery_tag": b"t"}, b"payload"
    )
    frame = decode_frame(encode_frame(3, performative))
    assert frame.channel == 3
    assert frame.performative is not None
    assert frame.performative.name == "transfer"
    assert frame.performative.payload == b"payload"
    assert frame.performative.fields["more"] is False
    assert frame.performative.fields["settled"] is False
    assert frame.performative.fields["message_format"] == 0


def test_an_attach_without_its_modes_gets_the_spec_defaults() -> None:
    performative = Performative("attach", {"name": "l", "handle": UInt(0), "role": False})
    fields = fields_of(encode_frame(1, performative))
    assert fields["snd_settle_mode"] == 2
    assert fields["rcv_settle_mode"] == 0
    assert fields["incomplete_unsettled"] is False
    assert fields["name"] == "l"


def test_an_open_without_a_frame_size_gets_the_largest() -> None:
    frame = decode_frame(encode_frame(0, Performative("open", {"container_id": "c"})))
    assert frame.performative is not None
    assert frame.performative.fields["max_frame_size"] == 4294967295
    assert frame.performative.fields["channel_max"] == 65535


def test_a_null_field_takes_its_default_too() -> None:
    performative = Performative("disposition", {"role": True, "first": UInt(0), "settled": None})
    fields = fields_of(encode_frame(0, performative))
    assert fields["settled"] is False


def test_sasl_frames_carry_their_mechanisms_and_outcome() -> None:
    mechanisms = decode_frame(encode_frame(0, sasl_mechanisms(["PLAIN"]), FRAME_SASL))
    assert mechanisms.kind == FRAME_SASL
    assert mechanisms.performative is not None
    found = mechanisms.performative.fields["sasl_server_mechanisms"]
    assert found == Array([Symbol("PLAIN")], 0xA3)
    outcome = Performative("sasl-outcome", {"code": 0})
    assert decode_frame(encode_frame(0, outcome, FRAME_SASL)).performative is not None


def test_a_frame_with_too_small_a_size_is_refused() -> None:
    with pytest.raises(FrameError):
        frame_size(struct.pack(">I", 7))
    with pytest.raises(FrameError):
        frame_size(struct.pack(">I", MAX_FRAME_BYTES + 1))
    assert frame_size(struct.pack(">I", 8)) == 8


def test_a_header_that_does_not_match_the_frame_is_refused() -> None:
    with pytest.raises(FrameError, match="header"):
        decode_frame(struct.pack(">IBBH", 12, 2, 0, 0))
    with pytest.raises(FrameError, match="header"):
        decode_frame(struct.pack(">IBBH", 8, 1, 0, 0))


def test_an_unknown_frame_type_is_refused() -> None:
    with pytest.raises(FrameError, match="type"):
        decode_frame(struct.pack(">IBBH", 8, 2, 5, 0))


def test_an_unknown_performative_is_refused() -> None:
    body = encode(Described(ULong(0x99), []))
    with pytest.raises(FrameError, match="not known"):
        decode_frame(struct.pack(">IBBH", 8 + len(body), 2, 0, 0) + body)


def test_a_performative_that_is_not_described_is_refused() -> None:
    body = encode(5)
    with pytest.raises(FrameError, match="described"):
        decode_frame(struct.pack(">IBBH", 8 + len(body), 2, 0, 0) + body)


def test_a_performative_without_a_list_of_fields_is_refused() -> None:
    body = encode(Described(ULong(0x10), 5))
    with pytest.raises(FrameError, match="not a list"):
        decode_frame(struct.pack(">IBBH", 8 + len(body), 2, 0, 0) + body)


def test_a_performative_with_too_many_fields_is_refused() -> None:
    body = encode(Described(ULong(0x17), [None, None]))
    with pytest.raises(FrameError, match="too many"):
        decode_frame(struct.pack(">IBBH", 8 + len(body), 2, 0, 0) + body)


def test_data_after_a_performative_that_is_not_a_transfer_is_refused() -> None:
    body = encode_performative(Performative("end", {})) + b"junk"
    with pytest.raises(FrameError, match="data after"):
        decode_frame(struct.pack(">IBBH", 8 + len(body), 2, 0, 0) + body)


def test_a_body_that_is_not_valid_data_is_refused() -> None:
    body = b"\xff"
    with pytest.raises(FrameError, match="not valid"):
        decode_frame(struct.pack(">IBBH", 8 + len(body), 2, 0, 0) + body)


def test_a_frame_too_big_to_send_is_refused() -> None:
    performative = Performative("transfer", {"handle": UInt(0)}, b"x" * MAX_FRAME_BYTES)
    with pytest.raises(FrameError, match="too big"):
        encode_frame(0, performative)


def test_the_source_and_target_fields_are_read_by_their_codes() -> None:
    assert terminus(Described(ULong(0x29), ["queue"]), TARGET)["address"] == "queue"
    assert terminus(Described(ULong(0x28), ["topic"]), SOURCE)["address"] == "topic"
    assert terminus(Described(ULong(0x29), ["q"]), SOURCE) == {}
    assert terminus(None, TARGET) == {}
    assert terminus(Described(ULong(0x29), 5), TARGET) == {}


def test_a_source_filter_map_is_read_from_its_own_field() -> None:
    names = ["topic", None, None, None, None, None, None, {"rule": "x"}]
    assert terminus(Described(ULong(0x28), names), SOURCE)["filter"] == {"rule": "x"}


def test_encode_performative_drops_trailing_empty_fields() -> None:
    body = encode_performative(Performative("flow", {"handle": UInt(1)}))
    assert body == encode(Described(ULong(0x13), [None, None, None, None, UInt(1)]))


def test_a_symbol_descriptor_gives_no_terminus_fields_instead_of_an_error() -> None:
    assert terminus(Described(Symbol("amqp:source"), ["queue"]), SOURCE) == {}


def test_a_target_reads_its_capabilities() -> None:
    names = ["queue", None, None, None, None, None, ["cap"]]
    assert terminus(Described(ULong(0x29), names), TARGET)["capabilities"] == ["cap"]
