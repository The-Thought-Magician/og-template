"""FETCH in memory: the attributes and sections a client asks for, and the bytes each one gives.

No database is used. The messages are built here, and each test checks the bytes that go out.
"""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.mailserver import imap_fetch
from app.mailserver.imap_wire import Atom, Literal, ProtocolError
from app.mailserver.tables_mail import MailItem

HEADERS = (
    b"Date: Tue, 1 Feb 2026 10:00:00 +0000\r\n"
    b"From: Ann <ann@example.com>\r\n"
    b"Reply-To: Help <help@example.org>\r\n"
    b"Sender: ann-desk@example.com\r\n"
    b"To: bob@example.net, Cy <cy@example.net>\r\n"
    b"Cc: dee@example.net\r\n"
    b"Bcc: eve@example.net\r\n"
    b"In-Reply-To: <parent@example.com>\r\n"
    b"Message-ID: <id@example.com>\r\n"
    b"Subject: hello\r\n"
    b"X-Note: first\r\n"
)
BODY = b"line one\r\nline two\r\n"
RAW = HEADERS + b"\r\n" + BODY
ENVELOPE = (
    b'("Tue, 1 Feb 2026 10:00:00 +0000" "hello" (("Ann" NIL "ann" "example.com")) '
    b'((NIL NIL "ann-desk" "example.com")) (("Help" NIL "help" "example.org")) '
    b'((NIL NIL "bob" "example.net")("Cy" NIL "cy" "example.net")) '
    b'((NIL NIL "dee" "example.net")) ((NIL NIL "eve" "example.net")) '
    b'"<parent@example.com>" "<id@example.com>")'
)
MULTIPART = (
    b"Subject: parts\r\n"
    b'Content-Type: multipart/alternative; boundary="XX"\r\n'
    b"\r\n"
    b"preamble\r\n"
    b"--XX\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n"
    b"\r\n"
    b"plain body\r\n"
    b"--XX\r\n"
    b"Content-Type: text/html\r\n"
    b"\r\n"
    b"<p>html body</p>\r\n"
    b"--XX--\r\n"
)


def _item(
    raw: bytes = RAW, uid: int = 7, flags: tuple[str, ...] = ("\\Seen",), modseq: int = 9
) -> MailItem:
    return MailItem(
        account_id=None,
        folder_id=None,
        uid=uid,
        modseq=modseq,
        flags=list(flags),
        internal_date=datetime(2026, 2, 1, 10, 0, tzinfo=UTC),
        size=len(raw),
        raw=raw,
    )


def _section(token: str) -> imap_fetch.Section:
    section = imap_fetch.plan([Atom(token)]).items[0]
    assert isinstance(section, imap_fetch.Section)
    return section


def _literal(label: bytes, data: bytes) -> bytes:
    return label + b" {%d}\r\n" % len(data) + data


def _fetch(item: MailItem, names: list[str], uid_mode: bool = False, modseq: bool = False) -> bytes:
    plan = imap_fetch.plan([Atom(name) for name in names])
    return imap_fetch.items_for(item, plan, imap_fetch.View(item), uid_mode, with_modseq=modseq)


@pytest.mark.parametrize(
    "args",
    [[], [Literal(b"FLAGS")], [Atom("FLAGS"), [Atom("UID")]]],
)
def test_fetch_refuses_missing_or_malformed_attributes(args: list) -> None:
    with pytest.raises(ProtocolError):
        imap_fetch.plan(args)


@pytest.mark.parametrize("token", ["BODY[]x", "BODY[1X]", "BODY[FOO]", "BODY[HEADER.FIELDS ()]"])
def test_bad_section_labels_are_refused(token: str) -> None:
    with pytest.raises(ProtocolError):
        imap_fetch.plan([Atom(token)])


def test_section_labels_keep_path_fields_and_partial_origin() -> None:
    header = _section("BODY[1.HEADER]")
    assert (header.path, header.what, header.peek, header.label) == (
        (1,),
        "HEADER",
        False,
        "BODY[1.HEADER]",
    )
    fields = _section("BODY.PEEK[HEADER.FIELDS (Subject X-Note)]")
    assert (fields.what, fields.names, fields.peek) == (
        "HEADER.FIELDS",
        frozenset({"subject", "x-note"}),
        True,
    )
    partial = _section("BODY[]<2.10>")
    assert (partial.label, partial.origin, partial.count) == ("BODY[]", 2, 10)


def test_macros_expand_to_their_items_and_unknown_names_are_refused() -> None:
    assert imap_fetch.plan([Atom("FAST")]).items == ["FLAGS", "INTERNALDATE", "RFC822.SIZE"]
    assert imap_fetch.plan([Atom("FULL")]).items == [
        "FLAGS",
        "INTERNALDATE",
        "RFC822.SIZE",
        "ENVELOPE",
        "BODY",
    ]
    with pytest.raises(ProtocolError):
        imap_fetch.plan([Atom("NOPE")])


def test_only_a_plain_body_read_marks_the_message_seen() -> None:
    assert imap_fetch.plan([Atom("BODY[]")]).sets_seen is True
    assert imap_fetch.plan([Atom("RFC822")]).sets_seen is True
    assert imap_fetch.plan([Atom("BODY.PEEK[]")]).sets_seen is False
    assert imap_fetch.plan([Atom("FLAGS")]).sets_seen is False
    assert imap_fetch.plan([Atom("MODSEQ")]).wants_modseq is True
    assert imap_fetch.plan([Atom("FLAGS")]).wants_modseq is False


def test_a_part_that_mime_cannot_split_is_served_as_one_whole_part() -> None:
    parts = b"".join(b"\r\n--B\r\n\r\nx" for _ in range(501))
    broken = b'Content-Type: multipart/mixed; boundary="B"\r\n\r\n' + parts + b"\r\n--B--\r\n"
    view = imap_fetch.View(_item(broken))
    assert view.root.children == []
    text = imap_fetch.Section(label="", path=(), what="TEXT", names=frozenset(), peek=True)
    assert imap_fetch.section_bytes(view, text) == broken


def test_text_and_partial_sections_cut_the_bytes_exactly() -> None:
    view = imap_fetch.View(_item(RAW))
    body = _section("BODY[TEXT]<3.4>")
    assert imap_fetch.section_bytes(view, body) == b"e on"
    tail = _section("BODY[TEXT]<10.100>")
    assert imap_fetch.section_bytes(view, tail) == b"line two\r\n"
    whole = _section("BODY[TEXT]")
    assert imap_fetch.section_bytes(view, whole) == BODY


def test_a_section_of_a_part_that_does_not_exist_is_empty() -> None:
    view = imap_fetch.View(_item(MULTIPART))
    missing = _section("BODY[3]")
    assert imap_fetch.section_bytes(view, missing) == b""
    second = _section("BODY[2.TEXT]")
    assert imap_fetch.section_bytes(view, second) == b"<p>html body</p>"


def test_header_fields_and_mime_sections_keep_their_lines() -> None:
    view = imap_fetch.View(_item(RAW))
    wanted = _section("BODY[HEADER.FIELDS (Subject X-Note)]")
    assert imap_fetch.section_bytes(view, wanted) == b"Subject: hello\r\nX-Note: first\r\n\r\n"
    unwanted = _section("BODY[HEADER.FIELDS.NOT (Subject Date)]")
    kept = [
        line
        for line in HEADERS.splitlines(keepends=True)
        if not line.startswith((b"Date:", b"Subject:"))
    ]
    assert imap_fetch.section_bytes(view, unwanted) == b"".join(kept) + b"\r\n"
    mime = _section("BODY[MIME]")
    assert imap_fetch.section_bytes(view, mime) == HEADERS + b"\r\n"


def test_envelope_reads_reply_to_and_sender_and_keeps_nil_for_none() -> None:
    assert imap_fetch.envelope(RAW) == ENVELOPE
    empty = imap_fetch.envelope(b"\r\nbody\r\n")
    assert empty == b"(" + b" ".join([b"NIL"] * 10) + b")"
    bare = imap_fetch.envelope(b"To: bob\r\nCc: <>\r\n\r\n")
    assert bare == b'(NIL NIL NIL NIL NIL ((NIL NIL NIL "bob")) NIL NIL NIL NIL)'


def test_internal_date_is_utc_with_a_space_before_a_single_digit_day() -> None:
    first = _item()
    assert imap_fetch.internal_date(first) == b'" 1-Feb-2026 10:00:00 +0000"'
    ten = _item()
    ten.internal_date = datetime(2026, 2, 10, 12, 0, tzinfo=timezone(timedelta(hours=2)))
    assert imap_fetch.internal_date(ten) == b'"10-Feb-2026 10:00:00 +0000"'


def test_uid_and_modseq_are_added_only_when_asked_and_not_twice() -> None:
    item = _item()
    out = _fetch(item, ["FLAGS", "RFC822.SIZE", "MODSEQ"], uid_mode=True)
    assert out == b"(UID 7 FLAGS (\\Seen) RFC822.SIZE %d MODSEQ (9))" % len(RAW)
    assert _fetch(item, ["UID", "FLAGS"], uid_mode=True) == b"(UID 7 FLAGS (\\Seen))"
    assert _fetch(item, ["FLAGS"], modseq=True) == b"(FLAGS (\\Seen) MODSEQ (9))"


def test_each_named_item_gives_its_own_form() -> None:
    item = _item()
    out = _fetch(item, ["INTERNALDATE", "ENVELOPE", "RFC822.SIZE"])
    assert out == (
        b'(INTERNALDATE " 1-Feb-2026 10:00:00 +0000" ENVELOPE '
        + ENVELOPE
        + b" RFC822.SIZE %d)" % len(RAW)
    )
    structure = _fetch(item, ["BODYSTRUCTURE", "BODY"])
    assert structure.startswith(b"(BODYSTRUCTURE (") and b" BODY (" in structure
    whole = _fetch(item, ["RFC822", "RFC822.TEXT", "RFC822.HEADER"])
    assert (
        whole
        == b"("
        + b" ".join(
            [
                _literal(b"RFC822", RAW),
                _literal(b"RFC822.TEXT", BODY),
                _literal(b"RFC822.HEADER", HEADERS + b"\r\n"),
            ]
        )
        + b")"
    )


def test_a_partial_section_is_labelled_with_its_origin() -> None:
    item = _item()
    plan = imap_fetch.plan([Atom("BODY.PEEK[]<0.4>")])
    out = imap_fetch.items_for(item, plan, imap_fetch.View(item), False, False)
    assert out == b"(" + _literal(b"BODY[]<0>", RAW[:4]) + b")"
