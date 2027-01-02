"""AMQP 1.0 frames: the 8 octet header, and the performative that each body starts with.

A frame is a header and a body. The body is a performative, and for a transfer the message bytes
follow it. Performatives are described lists; the fields of each list are named below in the
order the spec gives. A missing trailing field is read as null, then filled with its default.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Any

from app.cloud.bus.codec import (
    Array,
    CodecError,
    Described,
    Symbol,
    UInt,
    ULong,
    decode_value,
    encode,
)

HEADER_AMQP = b"AMQP\x00\x01\x00\x00"
HEADER_SASL = b"AMQP\x03\x01\x00\x00"
FRAME_AMQP = 0
FRAME_SASL = 1
MAX_FRAME_BYTES = 1024 * 1024
HEARTBEAT = struct.pack(">IBBH", 8, 2, FRAME_AMQP, 0)


class FrameError(ValueError):
    """The bytes are not a valid frame. The connection that sent them is closed."""


@dataclass(frozen=True)
class Performative:
    """One performative. payload holds the message bytes of a transfer and is empty otherwise."""

    name: str
    fields: dict[str, Any]
    payload: bytes = b""


@dataclass(frozen=True)
class Frame:
    """A frame. performative is None for a heartbeat, which is an empty frame."""

    channel: int
    kind: int
    performative: Performative | None


# Performative name: (descriptor code, field names in spec order).
SPECS: dict[str, tuple[int, tuple[str, ...]]] = {
    "open": (
        0x10,
        (
            "container_id",
            "hostname",
            "max_frame_size",
            "channel_max",
            "idle_timeout",
            "outgoing_locales",
            "incoming_locales",
            "offered_capabilities",
            "desired_capabilities",
            "properties",
        ),
    ),
    "begin": (
        0x11,
        (
            "remote_channel",
            "next_outgoing_id",
            "incoming_window",
            "outgoing_window",
            "handle_max",
            "offered_capabilities",
            "desired_capabilities",
            "properties",
        ),
    ),
    "attach": (
        0x12,
        (
            "name",
            "handle",
            "role",
            "snd_settle_mode",
            "rcv_settle_mode",
            "source",
            "target",
            "unsettled",
            "incomplete_unsettled",
            "initial_delivery_count",
            "max_message_size",
            "offered_capabilities",
            "desired_capabilities",
            "properties",
        ),
    ),
    "flow": (
        0x13,
        (
            "next_incoming_id",
            "incoming_window",
            "next_outgoing_id",
            "outgoing_window",
            "handle",
            "delivery_count",
            "link_credit",
            "available",
            "drain",
            "echo",
            "properties",
        ),
    ),
    "transfer": (
        0x14,
        (
            "handle",
            "delivery_id",
            "delivery_tag",
            "message_format",
            "settled",
            "more",
            "rcv_settle_mode",
            "state",
            "resume",
            "aborted",
            "batchable",
        ),
    ),
    "disposition": (
        0x15,
        ("role", "first", "last", "settled", "state", "batchable"),
    ),
    "detach": (0x16, ("handle", "closed", "error")),
    "end": (0x17, ("error",)),
    "close": (0x18, ("error",)),
    "sasl-mechanisms": (0x40, ("sasl_server_mechanisms",)),
    "sasl-init": (0x41, ("mechanism", "initial_response", "hostname")),
    "sasl-challenge": (0x42, ("challenge",)),
    "sasl-response": (0x43, ("response",)),
    "sasl-outcome": (0x44, ("code", "additional_data")),
}

# Defaults the spec gives to fields that may be left out. A null value takes the default too.
DEFAULTS: dict[str, dict[str, Any]] = {
    "open": {"max_frame_size": UInt(4294967295), "channel_max": 65535},
    "begin": {"handle_max": 4294967295},
    "attach": {"snd_settle_mode": 2, "rcv_settle_mode": 0, "incomplete_unsettled": False},
    "flow": {"drain": False, "echo": False},
    "transfer": {
        "message_format": 0,
        "settled": False,
        "more": False,
        "resume": False,
        "aborted": False,
        "batchable": False,
    },
    "disposition": {"settled": False, "batchable": False},
    "detach": {"closed": False},
}

# The fields of a source and of a target, in spec order, with their descriptor codes.
SOURCE = (
    0x28,
    (
        "address",
        "durable",
        "expiry_policy",
        "timeout",
        "dynamic",
        "dynamic_node_properties",
        "distribution_mode",
        "filter",
        "default_outcome",
        "outcomes",
        "capabilities",
    ),
)
TARGET = (
    0x29,
    (
        "address",
        "durable",
        "expiry_policy",
        "timeout",
        "dynamic",
        "dynamic_node_properties",
        "capabilities",
    ),
)


def frame_size(prefix: bytes) -> int:
    """Reads the size from the first four octets and refuses sizes out of range."""
    size = struct.unpack(">I", prefix)[0]
    if not 8 <= size <= MAX_FRAME_BYTES:
        raise FrameError("The frame size is not allowed.")
    return size


def decode_frame(raw: bytes) -> Frame:
    """Reads one whole frame, header included."""
    size, doff, kind, channel = struct.unpack(">IBBH", raw[:8])
    if len(raw) != size or doff < 2 or doff * 4 > size:
        raise FrameError("The frame header does not match the frame.")
    if kind not in (FRAME_AMQP, FRAME_SASL):
        raise FrameError("The frame type is not known.")
    body = raw[doff * 4 :]
    if not body:
        return Frame(channel, kind, None)
    try:
        return Frame(channel, kind, _performative(body))
    except CodecError as error:
        raise FrameError("The performative is not valid.") from error


def encode_frame(channel: int, performative: Performative | None = None, kind: int = 0) -> bytes:
    """Writes one frame. A transfer's payload goes after its performative."""
    if performative is None:
        return HEARTBEAT
    body = encode_performative(performative) + performative.payload
    size = 8 + len(body)
    if size > MAX_FRAME_BYTES:
        raise FrameError("The frame is too big to send.")
    return struct.pack(">IBBH", size, 2, kind, channel) + body


def encode_performative(performative: Performative) -> bytes:
    """Writes the described list of a performative, without trailing empty fields."""
    code, names = SPECS[performative.name]
    items = [performative.fields.get(name) for name in names]
    while items and items[-1] is None:
        items.pop()
    return encode(Described(ULong(code), items))


def _performative(body: bytes) -> Performative:
    value, end = decode_value(body)
    name = _name_of(value)
    if name != "transfer" and end != len(body):
        raise FrameError("A performative has data after it.")
    names = SPECS[name][1]
    if len(value.value) > len(names):
        raise FrameError("A performative has too many fields.")
    fields = {key: item for key, item in zip(names, value.value, strict=False)}
    for key in names:
        fields.setdefault(key, None)
    for key, default in DEFAULTS.get(name, {}).items():
        if fields[key] is None:
            fields[key] = default
    return Performative(name, fields, body[end:] if name == "transfer" else b"")


def _name_of(value: Any) -> str:
    if not isinstance(value, Described) or not isinstance(value.descriptor, int):
        raise FrameError("The performative is not a described list.")
    for name, (code, _) in SPECS.items():
        if code == int(value.descriptor):
            if not isinstance(value.value, list):
                raise FrameError("The performative fields are not a list.")
            return name
    raise FrameError("The performative is not known.")


def terminus(value: Any, spec: tuple[int, tuple[str, ...]]) -> dict[str, Any]:
    """Reads the fields of a source or a target. A null terminus gives no fields."""
    code, names = spec
    # A symbol descriptor is a terminus of another kind, so it gives no fields and no error.
    if not isinstance(value, Described) or not isinstance(value.descriptor, int):
        return {}
    if int(value.descriptor) != code:
        return {}
    items = value.value if isinstance(value.value, list) else []
    return {name: item for name, item in zip(names, items, strict=False)}


def sasl_mechanisms(names: list[str]) -> Performative:
    """The server's list of mechanisms, as an array of symbols."""
    symbols = Array([Symbol(name) for name in names], 0xA3)
    return Performative("sasl-mechanisms", {"sasl_server_mechanisms": symbols})


__all__ = [
    "FRAME_AMQP",
    "FRAME_SASL",
    "HEADER_AMQP",
    "HEADER_SASL",
    "MAX_FRAME_BYTES",
    "Frame",
    "FrameError",
    "Performative",
    "decode_frame",
    "encode_frame",
    "frame_size",
    "SOURCE",
    "TARGET",
    "sasl_mechanisms",
    "terminus",
]
