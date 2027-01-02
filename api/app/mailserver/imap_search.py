"""SEARCH criteria of IMAP: read them into a tree, then test each message of a folder.

Header, BODY and TEXT searches compare the text of the bytes, without decoding MIME parts or
encoded words (RFC 2047). A phrase in a base64 part or in an encoded header is therefore not
found (a known limit, not a confirmed gap in any client). Case is folded for all text tests.
"""

import email.utils
from dataclasses import dataclass
from datetime import UTC, date, datetime

from app.mailserver import imap_wire, message
from app.mailserver.imap_wire import Atom, ProtocolError, in_set, is_nil, parse_set
from app.mailserver.tables_mail import MailItem

FLAG_KEYS = {
    "ANSWERED": ("\\Answered", True),
    "UNANSWERED": ("\\Answered", False),
    "DELETED": ("\\Deleted", True),
    "UNDELETED": ("\\Deleted", False),
    "DRAFT": ("\\Draft", True),
    "UNDRAFT": ("\\Draft", False),
    "FLAGGED": ("\\Flagged", True),
    "UNFLAGGED": ("\\Flagged", False),
    "SEEN": ("\\Seen", True),
    "UNSEEN": ("\\Seen", False),
}
HEADER_KEYS = {"BCC": "bcc", "CC": "cc", "FROM": "from", "TO": "to", "SUBJECT": "subject"}
DATE_KEYS = {"BEFORE": "<", "ON": "=", "SINCE": ">="}
SENT_KEYS = {"SENTBEFORE": "<", "SENTON": "=", "SENTSINCE": ">="}
MAX_DEPTH = 50
DATE_FORMAT = "%d-%b-%Y"


@dataclass(frozen=True)
class Context:
    """The largest sequence number and UID of the folder, for the `*` in a set."""

    largest_seq: int
    largest_uid: int


def parse(tokens: list, ctx: Context, uid_mode: bool) -> tuple:
    """Read the criteria of one SEARCH. Several keys at the top level all must match."""
    if len(tokens) >= 2 and isinstance(tokens[0], Atom) and tokens[0].upper() == "CHARSET":
        tokens = tokens[2:]
    if not tokens:
        raise ProtocolError("SEARCH needs at least one criterion")
    reader = _Keys(tokens, ctx, uid_mode)
    keys: list[tuple] = []
    while reader.more():
        keys.append(reader.key(0))
    return ("and", tuple(keys))


class _Keys:
    def __init__(self, tokens: list, ctx: Context, uid_mode: bool) -> None:
        self.tokens = tokens
        self.pos = 0
        self.ctx = ctx
        self.uid_mode = uid_mode

    def more(self) -> bool:
        return self.pos < len(self.tokens)

    def take(self) -> object:
        if not self.more():
            raise ProtocolError("SEARCH ends too early")
        self.pos += 1
        return self.tokens[self.pos - 1]

    def text(self) -> str:
        token = self.take()
        if isinstance(token, list) or is_nil(token):
            raise ProtocolError("SEARCH needs a text")
        return imap_wire.text(token)

    def number(self) -> int:
        text = self.text()
        if not text.isdigit():
            raise ProtocolError("SEARCH needs a number")
        return int(text)

    def date(self) -> date:
        text = self.text()
        try:
            return datetime.strptime(text, DATE_FORMAT).date()
        except ValueError as error:
            raise ProtocolError("SEARCH needs a date such as 1-Feb-1994") from error

    def key(self, depth: int) -> tuple:
        if depth > MAX_DEPTH:
            raise ProtocolError("SEARCH nests too deep")
        token = self.take()
        if isinstance(token, list):
            inner = _Keys(token, self.ctx, self.uid_mode)
            keys: list[tuple] = []
            while inner.more():
                keys.append(inner.key(depth + 1))
            return ("and", tuple(keys))
        if not isinstance(token, Atom):
            raise ProtocolError("SEARCH has a text where a criterion belongs")
        return self._named(str(token).upper(), depth)

    def _named(self, name: str, depth: int) -> tuple:
        if name[0].isdigit() or name[0] in "*":
            ranges = parse_set(
                name, self.ctx.largest_uid if self.uid_mode else self.ctx.largest_seq
            )
            return ("uidset" if self.uid_mode else "seq", tuple(ranges))
        if name == "ALL":
            return ("and", ())
        if name in FLAG_KEYS:
            return ("flag",) + FLAG_KEYS[name]
        if name in ("NEW", "RECENT"):
            return ("none",)
        if name == "OLD":
            return ("all",)
        if name == "NOT":
            return ("not", self.key(depth + 1))
        if name == "OR":
            return ("or", self.key(depth + 1), self.key(depth + 1))
        if name in ("KEYWORD", "UNKEYWORD"):
            return ("keyword", self.text(), name == "KEYWORD")
        if name in HEADER_KEYS:
            return ("header", HEADER_KEYS[name], self.text())
        if name == "HEADER":
            field = self.text().lower()
            return ("header", field, self.text())
        if name == "BODY":
            return ("body", self.text())
        if name == "TEXT":
            return ("text", self.text())
        if name in DATE_KEYS:
            return ("idate", DATE_KEYS[name], self.date())
        if name in SENT_KEYS:
            return ("sentdate", SENT_KEYS[name], self.date())
        if name in ("LARGER", "SMALLER"):
            return ("size", ">" if name == "LARGER" else "<", self.number())
        if name == "UID":
            ranges = parse_set(self.text(), self.ctx.largest_uid)
            return ("uidset", tuple(ranges))
        if name == "MODSEQ":
            return self._modseq()
        raise ProtocolError(f"the search key {name} is not known")

    def _modseq(self) -> tuple:
        # An entry name is a quoted string, followed by a type and the value. A bare number is an
        # Atom, so it is the value and nothing is skipped.
        first = self.tokens[self.pos] if self.more() else None
        if (
            self.pos + 2 < len(self.tokens)
            and isinstance(first, str)
            and not isinstance(first, Atom)
        ):
            self.pos += 2  # the entry name and the type, which are not used here
        return ("modseq", self.number())


class Matcher:
    """Tests messages against a parsed tree. It keeps the parsed headers of each message."""

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self._headers: dict[int, list] = {}
        self._bodies: dict[int, str] = {}
        self._wholes: dict[int, str] = {}

    def run(self, node: tuple, items: list[MailItem]) -> list[tuple[int, MailItem]]:
        return [
            (seq, item) for seq, item in enumerate(items, start=1) if self.matches(node, item, seq)
        ]

    def matches(self, node: tuple, item: MailItem, seq: int) -> bool:
        kind = node[0]
        if kind == "and":
            return all(self.matches(sub, item, seq) for sub in node[1])
        if kind == "or":
            return self.matches(node[1], item, seq) or self.matches(node[2], item, seq)
        if kind == "not":
            return not self.matches(node[1], item, seq)
        if kind == "all":
            return True
        if kind == "none":
            return False
        if kind == "seq":
            return in_set(seq, list(node[1]))
        if kind == "uidset":
            return in_set(item.uid, list(node[1]))
        if kind == "flag":
            return (node[1] in item.flags) == node[2]
        if kind == "keyword":
            wanted = node[1].lower()
            has = any(flag.lower() == wanted for flag in item.flags)
            return has == node[2]
        if kind == "header":
            return self._header(item, node[1], node[2])
        if kind == "body":
            return node[1].casefold() in self._all_text(item, body_only=True)
        if kind == "text":
            return node[1].casefold() in self._all_text(item, body_only=False)
        if kind == "idate":
            return _compare(item.internal_date.astimezone(UTC).date(), node[1], node[2])
        if kind == "sentdate":
            sent = _sent_date(item.raw)
            return sent is not None and _compare(sent, node[1], node[2])
        if kind == "size":
            return item.size > node[2] if node[1] == ">" else item.size < node[2]
        return item.modseq >= node[1]  # the only kind left is "modseq"

    def _header(self, item: MailItem, name: str, needle: str) -> bool:
        fields = self._headers.get(id(item))
        if fields is None:
            fields = message.fields(item.raw)
            self._headers[id(item)] = fields
        wanted = needle.casefold()
        for field in fields:
            if field.name != name:
                continue
            _, _, raw_value = field.raw.partition(b":")
            value = " ".join(raw_value.decode("utf-8", "replace").split())
            if wanted == "" or wanted in value.casefold():
                return True
        return False

    def _all_text(self, item: MailItem, body_only: bool) -> str:
        key = id(item)
        if key not in self._bodies:
            head, body = message.split(item.raw)
            self._bodies[key] = body.decode("utf-8", "replace").casefold()
            self._wholes[key] = (head + body).decode("utf-8", "replace").casefold()
        return self._bodies[key] if body_only else self._wholes[key]


def _compare(day: date, op: str, wanted: date) -> bool:
    if op == "<":
        return day < wanted
    if op == "=":
        return day == wanted
    return day >= wanted


def _sent_date(raw: bytes) -> date | None:
    """The day written in the Date header. RFC 3501 says the time and timezone are disregarded."""
    values = message.values(raw, "date")
    if not values:
        return None
    try:
        return email.utils.parsedate_to_datetime(values[0]).date()
    except (TypeError, ValueError, IndexError):
        return None
