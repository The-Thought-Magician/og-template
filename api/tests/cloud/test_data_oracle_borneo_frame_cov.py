"""The framing of the Borneo protocol through the HTTP door, on Postgres: a message too short for
its serial version, bytes after the message, a header or payload that is not a map, an
operation code or table name of the wrong type, and an operation that needs a table and names
none. Each bad message is answered with HTTP 200 and the client's error number, never with a 500."""

import struct

import pytest

from app.cloud.data.oracle_borneo_codes import ILLEGAL_ARGUMENT, OP_GET
from app.cloud.data.oracle_nson import decode, encode

from .test_data_oracle_borneo import COMPARTMENT, Borneo, Refusal, borneo, make_users  # noqa: F401

BAD_MESSAGE = 17


def frame(body: object) -> bytes:
    return struct.pack(">h", 4) + encode(body)


async def answer_to(api: Borneo, raw: bytes) -> dict:
    response = await api.raw(raw)
    assert response.status_code == 200
    message = decode(response.content)
    assert isinstance(message, dict)
    return message


async def test_a_message_too_short_for_its_serial_version_is_a_bad_message(borneo: Borneo) -> None:
    assert (await answer_to(borneo, b"\x00"))["e"] == BAD_MESSAGE


async def test_bytes_after_the_message_make_it_a_bad_message(borneo: Borneo) -> None:
    valid = frame({"h": {"v": 4, "o": OP_GET, "n": "users"}, "p": {}})
    assert (await answer_to(borneo, valid + b"\x00"))["e"] == BAD_MESSAGE


async def test_a_header_that_is_not_a_map_is_a_bad_message(borneo: Borneo) -> None:
    assert (await answer_to(borneo, frame({"h": 5, "p": {}})))["e"] == BAD_MESSAGE


async def test_a_payload_that_is_not_a_map_is_a_bad_message(borneo: Borneo) -> None:
    header = {"v": 4, "o": OP_GET, "n": "users"}
    assert (await answer_to(borneo, frame({"h": header, "p": 5})))["e"] == BAD_MESSAGE


async def test_an_operation_code_that_is_not_a_whole_number_is_a_bad_message(
    borneo: Borneo,
) -> None:
    for code in ("get", True, None):
        raw = frame({"h": {"v": 4, "o": code}, "p": {}})
        assert (await answer_to(borneo, raw))["e"] == BAD_MESSAGE


async def test_a_table_name_that_is_not_text_is_a_bad_message(borneo: Borneo) -> None:
    raw = frame({"h": {"v": 4, "o": OP_GET, "n": 5}, "p": {}})
    assert (await answer_to(borneo, raw))["e"] == BAD_MESSAGE


async def test_an_operation_on_a_table_that_names_no_table_is_refused_in_a_sentence(
    borneo: Borneo,
) -> None:
    await make_users(borneo)
    with pytest.raises(Refusal) as caught:
        await borneo.op(OP_GET, None, {"k": {"id": 1}}, compartment=COMPARTMENT)
    assert caught.value.number == ILLEGAL_ARGUMENT
    assert "names no table" in caught.value.sentence
