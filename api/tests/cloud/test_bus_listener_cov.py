"""The listener's reads and answers that the other listener tests do not reach: bytes already read
from the socket are given back whole, and an administration answer with a status code that has no
standard phrase is sent with the phrase Unknown."""

from __future__ import annotations

import asyncio
from typing import cast

from app.cloud.bus.admin import Call, Reply
from app.cloud.bus.listener import TcpStream, _stream_of

from .test_bus_listener import HEADER_AMQP, FakeAdmin, Writer, admin_request, reader_of, through


def socket_writer() -> asyncio.StreamWriter:
    """A writer that keeps what it is sent, in the type the listener expects."""
    return cast("asyncio.StreamWriter", Writer())


async def test_bytes_already_read_from_the_socket_are_given_back_without_reading_more() -> None:
    stream = TcpStream(reader_of(b"unread"), socket_writer(), head=HEADER_AMQP)
    assert await stream.read_exactly(len(HEADER_AMQP)) == HEADER_AMQP
    assert await stream.read_exactly(6) == b"unread"


async def test_a_plain_amqp_header_read_back_in_full_is_the_header_itself() -> None:
    stream = await _stream_of(reader_of(HEADER_AMQP), socket_writer())
    assert isinstance(stream, TcpStream)
    assert await stream.read_exactly(4) == HEADER_AMQP[:4]


class UnnamedStatusAdmin(FakeAdmin):
    async def answer(self, call: Call) -> Reply:
        self.calls.append(call)
        return Reply(599, "<ok/>", {"Content-Type": "application/xml"})


async def test_an_answer_with_a_status_that_has_no_phrase_says_unknown_on_its_status_line() -> None:
    request = admin_request("GET", "/orders-1")
    stream, writer = await through(request, UnnamedStatusAdmin())
    assert stream is None
    out = bytes(writer.out)
    assert out.startswith(b"HTTP/1.1 599 Unknown\r\n")
    assert out.endswith(b"<ok/>")
