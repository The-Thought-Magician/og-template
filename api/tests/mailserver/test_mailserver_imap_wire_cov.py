"""IMAP line and token checks the other wire tests do not reach: a line that is too long (past the
stream limit and past MAX_LINE), a bare LF or a NUL byte in a line, a command that is not UTF-8,
a command with no name, a command that ends after its tag, a quoted text that is not closed or has
a control character, a section that is not closed, and literals that do not match the text."""

import asyncio

import pytest

from app.mailserver import imap_wire
from app.mailserver.imap_wire import ProtocolError


async def _no_continue() -> None:
    return None


def _stream(data: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


async def test_line_past_the_stream_limit_is_refused() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(b"a" * 70_000)
    with pytest.raises(ProtocolError, match="the line is too long"):
        await imap_wire.read_line(reader)


async def test_line_longer_than_the_line_limit_is_refused() -> None:
    line = b"a" * (imap_wire.MAX_LINE + 1) + b"\r\n"
    with pytest.raises(ProtocolError, match="the line is too long"):
        await imap_wire.read_line(_stream(line))


async def test_line_with_a_bare_line_feed_is_refused() -> None:
    with pytest.raises(ProtocolError, match="not allowed"):
        await imap_wire.read_line(_stream(b"a1 NOOP\n"))


async def test_line_with_a_nul_byte_is_refused() -> None:
    with pytest.raises(ProtocolError, match="not allowed"):
        await imap_wire.read_line(_stream(b"a1\x00 NOOP\r\n"))


async def test_command_that_is_not_utf8_is_refused() -> None:
    with pytest.raises(ProtocolError, match="not UTF-8"):
        await imap_wire.read_command(_stream(b"a1 NOOP \xff\r\n"), _no_continue, 100)


def test_unused_literal_in_a_line_without_a_tag_is_refused() -> None:
    with pytest.raises(ProtocolError, match="literals do not match"):
        imap_wire.tokens_of("PUTSCRIPT main", [b"keep;"])


def test_command_that_ends_after_its_tag_is_refused() -> None:
    with pytest.raises(ProtocolError, match="ends too early"):
        imap_wire.parse_command("a1", [])


def test_command_whose_name_is_quoted_is_refused() -> None:
    with pytest.raises(ProtocolError, match="no name"):
        imap_wire.parse_command('a1 "NOOP"', [])


def test_literal_that_the_text_does_not_use_is_refused() -> None:
    with pytest.raises(ProtocolError, match="literals do not match"):
        imap_wire.parse_command("a1 NOOP", [b"x"])


def test_quoted_text_that_is_not_closed_is_refused() -> None:
    with pytest.raises(ProtocolError, match="not closed"):
        imap_wire.parse_command('a1 LOGIN "ann', [])


def test_quoted_text_that_ends_in_a_backslash_is_refused() -> None:
    with pytest.raises(ProtocolError, match="not closed"):
        imap_wire.parse_command('a1 LOGIN "ann\\', [])


def test_quoted_text_with_a_control_character_is_refused() -> None:
    with pytest.raises(ProtocolError, match="control character"):
        imap_wire.parse_command('a1 LOGIN "a\x01b"', [])


def test_quoted_text_may_hold_a_tab() -> None:
    command = imap_wire.parse_command('a1 LOGIN "a\tb"', [])
    assert command.args == ["a\tb"]


def test_section_that_is_not_closed_is_refused() -> None:
    with pytest.raises(ProtocolError, match="section is not closed"):
        imap_wire.parse_command("a1 FETCH BODY[HEADER", [])
