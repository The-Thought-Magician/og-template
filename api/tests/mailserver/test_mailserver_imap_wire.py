"""IMAP wire format in app/mailserver/imap_wire.py: tokens, literals, sets and replies."""

import asyncio

import pytest

from app.mailserver import imap_wire
from app.mailserver.imap_wire import Atom, Literal, ProtocolError


def test_tokens_cover_atoms_quotes_lists_and_nil() -> None:
    command = imap_wire.parse_command('a1 FETCH 1:3 (FLAGS "a b" NIL \\Seen)', [])
    assert command.tag == "a1"
    assert command.name == "FETCH"
    assert command.args[0] == "1:3"
    assert command.args[1] == ["FLAGS", "a b", "NIL", "\\Seen"]
    assert imap_wire.is_nil(command.args[1][2])


def test_quoted_escapes_are_undone() -> None:
    command = imap_wire.parse_command('a1 LOGIN "me" "pa\\"ss\\\\"', [])
    assert command.args == ["me", 'pa"ss\\']


def test_bracket_section_keeps_spaces_and_parens() -> None:
    command = imap_wire.parse_command("a1 FETCH 1 BODY.PEEK[HEADER.FIELDS (DATE FROM)]<0.10>", [])
    assert command.args[1] == "BODY.PEEK[HEADER.FIELDS (DATE FROM)]<0.10>"


def test_literal_is_bytes_and_keeps_raw_data() -> None:
    raw = b"\xff\xfe not utf-8"
    command = imap_wire.parse_command("a1 APPEND INBOX \x00", [raw])
    assert isinstance(command.args[1], Literal)
    assert bytes(command.args[1]) == raw


def test_literal_text_is_decoded_when_text_is_wanted() -> None:
    assert imap_wire.text(Literal("Café".encode())) == "Café"
    with pytest.raises(ProtocolError):
        imap_wire.text(Literal(b"\xff"))
    with pytest.raises(ProtocolError):
        imap_wire.text(["a"])


def test_unbalanced_list_and_missing_tag_are_refused() -> None:
    with pytest.raises(ProtocolError):
        imap_wire.parse_command("a1 FETCH 1 (FLAGS", [])
    with pytest.raises(ProtocolError):
        imap_wire.parse_command("+ NOOP", [])
    with pytest.raises(ProtocolError):
        imap_wire.parse_command("a1 FETCH 1 {", [])


def test_literal_count_must_match() -> None:
    with pytest.raises(ProtocolError):
        imap_wire.parse_command("a1 NOOP \x00", [])


def test_sequence_sets_and_star() -> None:
    assert imap_wire.parse_set("1:3,5", 10) == [(1, 3), (5, 5)]
    assert imap_wire.parse_set("*", 7) == [(7, 7)]
    assert imap_wire.parse_set("9:4", 10) == [(4, 9)]
    assert imap_wire.in_set(2, imap_wire.parse_set("1:3", 10))
    assert not imap_wire.in_set(4, imap_wire.parse_set("1:3", 10))


@pytest.mark.parametrize("bad", ["0", "1,", "a", "1:", "99999999999999999999"])
def test_bad_sequence_sets_are_refused(bad: str) -> None:
    with pytest.raises(ProtocolError):
        imap_wire.parse_set(bad, 10)


def test_astring_chooses_atom_quote_or_literal() -> None:
    assert imap_wire.astring("INBOX") == b"INBOX"
    assert imap_wire.astring("My Box") == b'"My Box"'
    assert imap_wire.astring("two\nlines") == b"{9}\r\ntwo\nlines"
    assert imap_wire.nstring(None) == b"NIL"


def test_tagged_and_untagged_lines_end_with_crlf() -> None:
    assert imap_wire.tagged("a1", "OK", "done", "READ-WRITE") == b"a1 OK [READ-WRITE] done\r\n"
    assert imap_wire.untagged(b"OK", b"fine") == b"* OK fine\r\n"


def test_read_command_reads_literals_from_a_stream() -> None:
    async def run() -> tuple[imap_wire.Command, list[bool]]:
        reader = asyncio.StreamReader()
        reader.feed_data(b"a1 LOGIN {4}\r\nuser {3+}\r\npwd\r\n")
        reader.feed_eof()
        continued: list[bool] = []

        async def write_continue() -> None:
            continued.append(True)

        command = await imap_wire.read_command(reader, write_continue, 100)
        return command, continued

    command, continued = asyncio.run(run())
    assert command.name == "LOGIN"
    assert [imap_wire.text(arg) for arg in command.args] == ["user", "pwd"]
    assert continued == [True]


def test_read_command_refuses_too_large_literal() -> None:
    async def run() -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(b"a1 APPEND INBOX {50+}\r\n")
        reader.feed_eof()

        async def write_continue() -> None:
            return None

        await imap_wire.read_command(reader, write_continue, 10)

    with pytest.raises(ProtocolError):
        asyncio.run(run())


def test_tokens_of_reads_a_line_without_a_tag() -> None:
    assert imap_wire.tokens_of('PUTSCRIPT "main" \x00', [b"keep;"]) == [
        "PUTSCRIPT",
        "main",
        Literal(b"keep;"),
    ]
    assert imap_wire.tokens_of("", []) == []


def test_atoms_are_a_str_subclass() -> None:
    assert isinstance(Atom("x"), str)
