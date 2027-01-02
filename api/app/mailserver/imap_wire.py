"""The IMAP wire format: read a command with its literals, split it into tokens, and write replies.

A command is read line by line. A literal `{n}` or `{n+}` at the end of a line is read as exactly
n bytes, and a `{n}` literal gets a `+` continuation first. In the text that the tokenizer sees,
each literal is one NUL character, and the literals are taken in order.

Tokens: an `Atom` is a bare word (command names, flags, numbers, NIL is a word too), a `str` is a
quoted string or a literal, `None` is NIL, and a `list` is a parenthesised list.
Replies are bytes. A text that is not plain is sent as a literal, so any name can be sent.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

MAX_LINE = 16_384
MAX_TAG = 128
LITERAL_END = re.compile(rb"\{(\d+)(\+?)\}\r\n\Z")
ATOM_CHARS = frozenset(chr(code) for code in range(0x21, 0x7F)) - set('(){"')
PLAIN_ASTRING = re.compile(r"[A-Za-z0-9_.\-]+")
MAX_SEQUENCE = 2**53
# Lists inside lists, as SEARCH and STORE use them. Deeper ones are refused before recursion grows.
MAX_NESTING = 32


class ProtocolError(Exception):
    """The command cannot be read. The text is sent to the client after BAD."""


class ClientGone(Exception):
    """The connection ended in the middle of a line."""


class Atom(str):
    """A bare word of the command. Command names are compared in upper case."""


class Literal(bytes):
    """The bytes of a literal. It may be text, or raw message data that is not UTF-8."""


def text(token: object) -> str:
    """The text of a string or a literal. Anything else is refused with a plain sentence."""
    if isinstance(token, str):
        return str(token)
    if isinstance(token, Literal):
        try:
            return bytes(token).decode("utf-8")
        except UnicodeDecodeError as error:
            raise ProtocolError("a literal is not UTF-8") from error
    raise ProtocolError("an argument is not a text")


@dataclass
class Command:
    tag: str
    name: str
    args: list


def is_nil(token: object) -> bool:
    return token is None or (isinstance(token, Atom) and token.upper() == "NIL")


async def read_line(reader: asyncio.StreamReader) -> bytes:
    """One line with its CRLF. Lines over MAX_LINE bytes are refused."""
    try:
        line = await reader.readuntil(b"\n")
    except asyncio.LimitOverrunError as error:
        raise ProtocolError("the line is too long") from error
    except asyncio.IncompleteReadError as error:
        raise ClientGone() from error
    if len(line) > MAX_LINE:
        raise ProtocolError("the line is too long")
    if b"\x00" in line or not line.endswith(b"\r\n"):
        raise ProtocolError("the line has a character that is not allowed")
    return line


async def read_text(
    reader: asyncio.StreamReader,
    write_continue: Callable[[], Awaitable[None]],
    max_literal: int,
) -> tuple[str, list[bytes]]:
    """One logical line with its literals: the text, and the literal bytes in order."""
    parts: list[bytes] = []
    literals: list[bytes] = []
    while True:
        line = await read_line(reader)
        match = LITERAL_END.search(line)
        if match is None:
            parts.append(line[:-2])
            break
        size = int(match.group(1))
        if size > max_literal:
            raise ProtocolError("the literal is too large")
        if not match.group(2):
            await write_continue()
        literals.append(await reader.readexactly(size))
        parts.append(line[: match.start()] + b"\x00")
    try:
        text = b"".join(parts).decode("utf-8")
    except UnicodeDecodeError as error:
        raise ProtocolError("the command is not UTF-8") from error
    return text, literals


async def read_command(
    reader: asyncio.StreamReader,
    write_continue: Callable[[], Awaitable[None]],
    max_literal: int,
) -> Command:
    """Read one command, its literals included. `write_continue` sends the `+` for a sync
    literal."""
    text, literals = await read_text(reader, write_continue, max_literal)
    return parse_command(text, literals)


def tokens_of(text: str, literals: list[bytes]) -> list:
    """All the tokens of a line, with no tag. ManageSieve uses this; IMAP uses parse_command."""
    reader = _Tokens(text, literals)
    out: list = []
    while True:
        reader.skip_spaces()
        if reader.at_end():
            break
        out.append(reader.value())
    if reader.used != len(literals):
        raise ProtocolError("the command literals do not match")
    return out


def parse_command(text: str, literals: list[bytes]) -> Command:
    """Split `tag SP name [SP args]` into its parts. Raises ProtocolError on bad syntax."""
    reader = _Tokens(text, literals)
    tag = reader.value()
    if not isinstance(tag, Atom) or len(tag) > MAX_TAG or tag in ("+", "*"):
        raise ProtocolError("the command has no valid tag")
    reader.skip_spaces()
    name = reader.value()
    if not isinstance(name, Atom):
        raise ProtocolError("the command has no name")
    args: list = []
    while True:
        reader.skip_spaces()
        if reader.at_end():
            break
        args.append(reader.value())
    if reader.used != len(literals):
        raise ProtocolError("the command literals do not match")
    return Command(tag=str(tag), name=str(name).upper(), args=args)


class _Tokens:
    def __init__(self, text: str, literals: list[bytes]) -> None:
        self.text = text
        self.pos = 0
        self.literals = literals
        self.used = 0
        self.depth = 0

    def at_end(self) -> bool:
        return self.pos >= len(self.text)

    def skip_spaces(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos] == " ":
            self.pos += 1

    def value(self) -> object:
        if self.at_end():
            raise ProtocolError("the command ends too early")
        ch = self.text[self.pos]
        if ch == "(":
            return self._list()
        if ch == '"':
            return self._quoted()
        if ch == "\x00":
            return self._literal()
        return self._atom()

    def _list(self) -> list:
        self.depth += 1
        if self.depth > MAX_NESTING:
            raise ProtocolError("the lists nest too deep")
        self.pos += 1
        items: list = []
        while True:
            self.skip_spaces()
            if self.at_end():
                raise ProtocolError("a list is not closed")
            if self.text[self.pos] == ")":
                self.pos += 1
                self.depth -= 1
                return items
            items.append(self.value())

    def _quoted(self) -> str:
        self.pos += 1
        out: list[str] = []
        while True:
            if self.at_end():
                raise ProtocolError("a quoted text is not closed")
            ch = self.text[self.pos]
            self.pos += 1
            if ch == '"':
                return "".join(out)
            if ch == "\\":
                if self.at_end():
                    raise ProtocolError("a quoted text is not closed")
                ch = self.text[self.pos]
                self.pos += 1
            if ord(ch) < 0x20 and ch != "\t":
                raise ProtocolError("a quoted text has a control character")
            out.append(ch)

    def _literal(self) -> Literal:
        if self.used >= len(self.literals):
            raise ProtocolError("the command literals do not match")
        data = self.literals[self.used]
        self.used += 1
        self.pos += 1
        return Literal(data)

    def _atom(self) -> Atom:
        start = self.pos
        while self.pos < len(self.text):
            ch = self.text[self.pos]
            if ch == "[":
                close = self.text.find("]", self.pos)
                if close == -1:
                    raise ProtocolError("a section is not closed")
                self.pos = close + 1
                continue
            if ch not in ATOM_CHARS:
                break
            self.pos += 1
        if self.pos == start:
            raise ProtocolError("the command has a character that is not allowed")
        return Atom(self.text[start : self.pos])


def parse_set(text: str, largest: int) -> list[tuple[int, int]]:
    """A sequence set such as 1:3,5,9:* as ranges. `*` means `largest`."""
    ranges: list[tuple[int, int]] = []
    for part in text.split(","):
        low, sep, high = part.partition(":")
        first = _number(low, largest)
        second = _number(high, largest) if sep else first
        ranges.append((min(first, second), max(first, second)))
    return ranges


def _number(text: str, largest: int) -> int:
    if text == "*":
        return max(largest, 1)
    if not text.isdigit() or len(text) > 16:
        raise ProtocolError("the sequence set is not valid")
    value = int(text)
    if value < 1 or value > MAX_SEQUENCE:
        raise ProtocolError("the sequence set is not valid")
    return value


def in_set(value: int, ranges: list[tuple[int, int]]) -> bool:
    return any(low <= value <= high for low, high in ranges)


def astring(value: str) -> bytes:
    """A text as an atom, a quoted string, or a literal, whichever is right for it."""
    if PLAIN_ASTRING.fullmatch(value):
        return value.encode()
    return qstring(value)


def qstring(value: str) -> bytes:
    """A text as a quoted string, or a literal when it cannot be quoted. Never an atom."""
    data = value.encode("utf-8")
    if data.isascii() and not any(ch in value for ch in '\r\n\x00"\\'):
        return b'"' + data + b'"'
    return b"{%d}\r\n" % len(data) + data


def nstring(value: str | None) -> bytes:
    """NIL, or the text as a string (for ENVELOPE and BODYSTRUCTURE, where an atom is not
    allowed)."""
    return b"NIL" if value is None else qstring(value)


def flag_list(flags: list[str] | tuple[str, ...]) -> bytes:
    return b"(" + " ".join(flags).encode("ascii") + b")"


def line(*parts: bytes) -> bytes:
    """Join the parts with spaces and end the line with CRLF."""
    return b" ".join(parts) + b"\r\n"


def untagged(*parts: bytes) -> bytes:
    return line(b"*", *parts)


def tagged(tag: str, status: str, text: str, code: str = "") -> bytes:
    """A status line, such as `a1 OK [READ-WRITE] SELECT completed`.

    The text may hold what the client sent, such as a folder name from a literal. A line break in
    it would start a new reply line, so each control character becomes a space here.
    """
    head = [tag.encode(), status.encode()]
    if code:
        head.append(b"[" + code.encode() + b"]")
    return line(*head, _one_line(text).encode("utf-8"))


def _one_line(text: str) -> str:
    return "".join(" " if ord(ch) < 0x20 or ord(ch) == 0x7F else ch for ch in text)


@dataclass
class Result:
    """What one command produced: untagged lines, then the status. `selected` is set by SELECT."""

    lines: list[bytes] = field(default_factory=list)
    code: str = ""
    text: str = "done"
    selected: object | None = None
    unselect: bool = False
