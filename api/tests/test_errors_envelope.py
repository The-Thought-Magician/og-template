"""Reading an envelope: lengths, newlines, unpacking limits and refusals. No network, no
database."""

import gzip
import json
import zlib

import pytest

from app.errors import envelope


def _item(kind: str, payload: bytes, *, length: bool = True) -> bytes:
    head: dict[str, object] = {"type": kind}
    if length:
        head["length"] = len(payload)
    return json.dumps(head).encode() + b"\n" + payload


def test_reads_items_by_their_length() -> None:
    body = b'{"event_id":"a"}\n' + _item("event", b'{"message":"x\ny"}') + b"\n"
    header, found = envelope.items(body)
    assert header == {"event_id": "a"}
    assert [(item.type, item.payload) for item in found] == [("event", b'{"message":"x\ny"}')]


def test_reads_a_payload_without_length_to_the_newline() -> None:
    body = b"{}\n" + b'{"type":"session"}\n{"started":"now"}\n'
    _, found = envelope.items(body)
    assert found == [envelope.Item("session", b'{"started":"now"}')]


def test_a_payload_without_length_may_end_the_body() -> None:
    body = b"{}\n" + b'{"type":"attachment"}\nlast'
    _, found = envelope.items(body)
    assert found == [envelope.Item("attachment", b"last")]


def test_empty_envelope_has_no_items() -> None:
    assert envelope.items(b"{}") == ({}, [])
    assert envelope.items(b"{}\n") == ({}, [])


def test_length_past_the_end_is_malformed() -> None:
    body = b"{}\n" + json.dumps({"type": "event", "length": 99}).encode() + b"\n{}"
    with pytest.raises(envelope.Malformed, match="shorter"):
        envelope.items(body)


def test_other_byte_after_a_length_payload_is_malformed() -> None:
    payload = b'{"a":1}'
    body = b"{}\n" + json.dumps({"type": "event", "length": len(payload)}).encode() + b"\n"
    body += payload + b"X"
    with pytest.raises(envelope.Malformed, match="newline"):
        envelope.items(body)


@pytest.mark.parametrize("length", [-1, "3", True, 1.5])
def test_bad_length_is_malformed(length: object) -> None:
    body = b'{}\n{"type":"event","length":' + json.dumps(length).encode() + b"}\n{}"
    with pytest.raises(envelope.Malformed, match="length"):
        envelope.items(body)


def test_header_that_is_not_json_is_malformed() -> None:
    with pytest.raises(envelope.Malformed, match="not JSON"):
        envelope.items(b"{nope\n")


def test_header_that_is_not_an_object_is_malformed() -> None:
    with pytest.raises(envelope.Malformed, match="not an object"):
        envelope.items(b"[]\n")


def test_item_without_a_type_is_malformed() -> None:
    with pytest.raises(envelope.Malformed, match="no type"):
        envelope.items(b'{}\n{"length":0}\n')


def test_too_many_items_is_malformed() -> None:
    one = _item("session", b"{}")
    body = b"{}\n" + b"\n".join([one] * (envelope.MAX_ITEMS + 1))
    with pytest.raises(envelope.Malformed, match="too many"):
        envelope.items(body)


def test_decode_identity_passes_through_within_the_limit() -> None:
    assert envelope.decode(b"abc", "", 3) == b"abc"
    assert envelope.decode(b"abc", "identity", 10) == b"abc"


def test_decode_identity_over_the_limit_is_too_large() -> None:
    with pytest.raises(envelope.TooLarge):
        envelope.decode(b"abcd", "", 3)


def test_decode_gzip_round_trip() -> None:
    text = b"x" * 1000
    assert envelope.decode(gzip.compress(text), "gzip", 5000) == text


def test_decode_deflate_round_trip() -> None:
    text = b"hello"
    assert envelope.decode(zlib.compress(text), "deflate", 100) == text


def test_decode_gzip_bomb_stops_at_the_limit() -> None:
    bomb = gzip.compress(b"\0" * 1_000_000)
    with pytest.raises(envelope.TooLarge):
        envelope.decode(bomb, "gzip", 1000)


def test_decode_gzip_one_byte_over_the_limit_is_too_large() -> None:
    body = gzip.compress(b"a" * 500)
    assert envelope.decode(body, "gzip", 500) == b"a" * 500
    with pytest.raises(envelope.TooLarge):
        envelope.decode(body, "gzip", 499)


def test_decode_broken_gzip_is_malformed() -> None:
    with pytest.raises(envelope.Malformed, match="unpacked"):
        envelope.decode(b"not gzip at all", "gzip", 100)


def test_decode_other_encoding_is_unsupported() -> None:
    with pytest.raises(envelope.Unsupported):
        envelope.decode(b"x", "zstd", 100)


def test_event_json_must_be_an_object() -> None:
    assert envelope.event_json(b'{"a": 1}') == {"a": 1}
    with pytest.raises(envelope.Malformed, match="not an object"):
        envelope.event_json(b"[1]")
    with pytest.raises(envelope.Malformed, match="not JSON"):
        envelope.event_json(b"{")


def test_store_event_reads_one_object() -> None:
    assert envelope.store_event(b'{"message":"m"}') == {"message": "m"}
