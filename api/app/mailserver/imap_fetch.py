"""FETCH of IMAP: read the data items that a client asks for, and write them for one message.

Each item is a label and a value. A value that is text or bytes is written as a literal, so the
bytes of a message go out unchanged. The body sections use the MIME parts of `imap_mime`.
"""

import email.utils
import re
from dataclasses import dataclass, field
from datetime import UTC

from app.mailserver import imap_mime, message
from app.mailserver.imap_wire import Atom, ProtocolError, flag_list, nstring
from app.mailserver.tables_mail import MailItem

MACROS = {
    "ALL": ("FLAGS", "INTERNALDATE", "RFC822.SIZE", "ENVELOPE"),
    "FAST": ("FLAGS", "INTERNALDATE", "RFC822.SIZE"),
    "FULL": ("FLAGS", "INTERNALDATE", "RFC822.SIZE", "ENVELOPE", "BODY"),
}
SIMPLE = frozenset(
    {
        "BODY",
        "BODYSTRUCTURE",
        "ENVELOPE",
        "FLAGS",
        "INTERNALDATE",
        "MODSEQ",
        "RFC822",
        "RFC822.HEADER",
        "RFC822.SIZE",
        "RFC822.TEXT",
        "UID",
    }
)
SECTION = re.compile(r"(BODY|BODY\.PEEK)\[([^\]]*)\](?:<(\d+)\.(\d+)>)?", re.IGNORECASE)
SECTION_PATH = re.compile(r"(\d+(?:\.\d+)*)")
FIELDS = re.compile(r"(HEADER\.FIELDS(?:\.NOT)?) \((.*)\)", re.IGNORECASE)


@dataclass(frozen=True)
class Section:
    """One BODY[...] item. `label` is how the client wrote it, without PEEK."""

    label: str
    path: tuple[int, ...]
    what: str
    names: frozenset[str]
    peek: bool
    origin: int | None = None
    count: int | None = None


@dataclass
class Plan:
    """The items of a FETCH: plain names, or sections. `sets_seen` is True when a read marks it."""

    items: list[str | Section] = field(default_factory=list)
    sets_seen: bool = False
    wants_modseq: bool = False


def plan(args: list) -> Plan:
    """Read the attribute part of FETCH: a macro, one item, or a list of items."""
    if not args:
        raise ProtocolError("FETCH needs attributes")
    raw = args[0] if len(args) == 1 and isinstance(args[0], list) else args
    out = Plan()
    for token in raw:
        if not isinstance(token, Atom):
            raise ProtocolError("a FETCH attribute is not valid")
        name = str(token).upper()
        if name in MACROS:
            for sub in MACROS[name]:
                _add(out, sub, str(token))
        elif name.startswith(("BODY[", "BODY.PEEK[")):
            section = _section(str(token))
            out.items.append(section)
            out.sets_seen = out.sets_seen or not section.peek
        else:
            _add(out, name, str(token))
    if any(isinstance(item, str) and item == "MODSEQ" for item in out.items):
        out.wants_modseq = True
    return out


def _add(out: Plan, name: str, text: str) -> None:
    if name not in SIMPLE:
        raise ProtocolError(f"the FETCH item {text} is not known")
    if name in ("RFC822", "RFC822.TEXT"):
        out.sets_seen = True
    out.items.append(name)


def _section(token: str) -> Section:
    match = SECTION.fullmatch(token)
    if match is None:
        raise ProtocolError(f"the FETCH item {token} is not known")
    spec = match.group(2)
    peek = match.group(1).upper().endswith("PEEK")
    origin = int(match.group(3)) if match.group(3) is not None else None
    count = int(match.group(4)) if match.group(4) is not None else None
    numbers: tuple[int, ...] = ()
    rest = spec
    found = SECTION_PATH.match(spec)
    if found:
        numbers = tuple(int(part) for part in found.group(1).split("."))
        rest = spec[found.end() :]
        if rest.startswith("."):
            rest = rest[1:]
        elif rest:
            raise ProtocolError("the section is not valid")
    word = rest.strip()
    upper = word.upper()
    names: frozenset[str] = frozenset()
    if upper in ("", "HEADER", "TEXT", "MIME"):
        what = upper
    else:
        fields = FIELDS.fullmatch(word)
        if fields is None:
            raise ProtocolError("the section is not valid")
        what = fields.group(1).upper()
        names = frozenset(part.lower() for part in fields.group(2).split())
    if not names and what.startswith("HEADER.FIELDS"):
        raise ProtocolError("the section needs field names")
    return Section(
        label=f"BODY[{spec}]",
        path=numbers,
        what=what,
        names=names,
        peek=peek,
        origin=origin,
        count=count,
    )


class View:
    """One stored message, with its MIME tree parsed once when a section needs it."""

    def __init__(self, item: MailItem) -> None:
        self.item = item
        self._root: imap_mime.Part | None = None

    @property
    def root(self) -> imap_mime.Part:
        if self._root is None:
            try:
                self._root = imap_mime.parse(self.item.raw)
            except ValueError:
                self._root = imap_mime.Part(raw=self.item.raw, head=b"", body=self.item.raw)
        return self._root


def section_bytes(view: View, sec: Section) -> bytes:
    """The bytes of a section, cut to its origin and count when it is partial."""
    part = imap_mime.find(view.root, list(sec.path)) if sec.path else view.root
    if part is None:
        return b""
    data = _section_data(part, sec)
    if sec.origin is not None:
        end = None if sec.count is None else sec.origin + sec.count
        return data[sec.origin : end]
    return data


def _section_data(part: imap_mime.Part, sec: Section) -> bytes:
    if sec.what == "":
        return part.raw if not sec.path else part.body
    if sec.what == "TEXT":
        return part.body
    if sec.what in ("HEADER", "MIME"):
        return part.head + b"\r\n"
    wanted = sec.names
    keep = sec.what == "HEADER.FIELDS"
    chosen = [f.raw for f in message.fields(part.head) if (f.name in wanted) == keep]
    return b"".join(chosen) + b"\r\n"


def envelope(raw: bytes) -> bytes:
    """ENVELOPE as RFC 9051 writes it: date, subject, the address lists, and the ids."""

    def one(name: str) -> str | None:
        values = message.values(raw, name)
        return values[0] if values else None

    def addresses(name: str) -> bytes:
        pairs = email.utils.getaddresses(message.values(raw, name))
        pairs = [(display, addr) for display, addr in pairs if addr]
        if not pairs:
            return b"NIL"
        return b"(" + b"".join(_address(display, addr) for display, addr in pairs) + b")"

    sender = addresses("from")
    reply = addresses("reply-to")
    if reply == b"NIL":
        reply = sender
    sender_field = addresses("sender")
    if sender_field == b"NIL":
        sender_field = sender
    parts = [
        nstring(one("date")),
        nstring(one("subject")),
        sender,
        sender_field,
        reply,
        addresses("to"),
        addresses("cc"),
        addresses("bcc"),
        nstring(one("in-reply-to")),
        nstring(one("message-id")),
    ]
    return b"(" + b" ".join(parts) + b")"


def _address(display: str, addr: str) -> bytes:
    local, _, domain = addr.rpartition("@")
    name = display or None
    return (
        b"("
        + nstring(name)
        + b" NIL "
        + nstring(local or None)
        + b" "
        + nstring(domain or None)
        + b")"
    )


def internal_date(item: MailItem) -> bytes:
    stamp = item.internal_date.astimezone(UTC).strftime("%d-%b-%Y %H:%M:%S +0000")
    if stamp.startswith("0"):
        stamp = " " + stamp[1:]
    return b'"' + stamp.encode("ascii") + b'"'


def items_for(item: MailItem, fetch: Plan, view: View, uid_mode: bool, with_modseq: bool) -> bytes:
    """The parenthesised data items of one message. A UID command always adds UID, as RFC 9051
    asks."""
    out: list[bytes] = []
    wanted: list[str | Section] = list(fetch.items)
    if with_modseq and "MODSEQ" not in wanted:
        wanted.append("MODSEQ")
    if uid_mode and "UID" not in wanted:
        out.append(b"UID " + str(item.uid).encode("ascii"))
    for entry in wanted:
        if isinstance(entry, Section):
            out.append(_literal_pair(entry.label, section_bytes(view, entry), entry))
        else:
            out.append(_named(entry, item, view))
    return b"(" + b" ".join(out) + b")"


def _named(name: str, item: MailItem, view: View) -> bytes:
    if name == "FLAGS":
        return b"FLAGS " + flag_list(item.flags)
    if name == "UID":
        return b"UID " + str(item.uid).encode("ascii")
    if name == "MODSEQ":
        return b"MODSEQ (" + str(item.modseq).encode("ascii") + b")"
    if name == "INTERNALDATE":
        return b"INTERNALDATE " + internal_date(item)
    if name == "RFC822.SIZE":
        return b"RFC822.SIZE " + str(item.size).encode("ascii")
    if name == "ENVELOPE":
        return b"ENVELOPE " + envelope(item.raw)
    if name == "BODYSTRUCTURE":
        return b"BODYSTRUCTURE " + imap_mime.bodystructure(view.root, extensible=True)
    if name == "BODY":
        return b"BODY " + imap_mime.bodystructure(view.root, extensible=False)
    whole = Section(label="", path=(), what="", names=frozenset(), peek=True)
    if name == "RFC822":
        return _literal_pair("RFC822", section_bytes(view, whole), whole)
    if name == "RFC822.TEXT":
        text = Section(label="", path=(), what="TEXT", names=frozenset(), peek=True)
        return _literal_pair("RFC822.TEXT", section_bytes(view, text), text)
    head = Section(label="", path=(), what="HEADER", names=frozenset(), peek=True)
    return _literal_pair("RFC822.HEADER", section_bytes(view, head), head)


def _literal_pair(label: str, data: bytes, sec: Section) -> bytes:
    name = label
    if sec.origin is not None:
        name = f"{label}<{sec.origin}>"
    return name.encode("utf-8") + b" " + b"{%d}\r\n" % len(data) + data
