"""MIME parts, FETCH sections and SEARCH criteria of IMAP, on messages that are built in memory."""

from collections.abc import Sequence
from datetime import UTC, datetime

import pytest

from app.mailserver import imap_fetch, imap_mime, imap_search
from app.mailserver.imap_wire import Atom, ProtocolError
from app.mailserver.tables_mail import MailItem

MULTIPART = (
    b"From: Ann <ann@example.com>\r\n"
    b"To: bob@example.net, Cy <cy@example.net>\r\n"
    b"Subject: hello\r\n"
    b"Date: Tue, 1 Feb 2026 10:00:00 +0000\r\n"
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


def _item(raw: bytes, uid: int = 1, flags: Sequence[str] = (), modseq: int = 5) -> MailItem:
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


def test_parts_are_cut_as_exact_bytes() -> None:
    root = imap_mime.parse(MULTIPART)
    assert [child.kind for child in root.children] == [("text", "plain"), ("text", "html")]
    assert root.children[0].body == b"plain body"
    assert root.children[1].body == b"<p>html body</p>"


def test_part_path_and_missing_part() -> None:
    root = imap_mime.parse(MULTIPART)
    second = imap_mime.find(root, [2])
    assert second is not None and second.body == b"<p>html body</p>"
    assert imap_mime.find(root, [3]) is None
    single = imap_mime.parse(b"Subject: x\r\n\r\nhi")
    plain = imap_mime.find(single, [1])
    assert plain is not None and plain.body == b"hi"


def test_bodystructure_of_single_and_multipart() -> None:
    root = imap_mime.parse(MULTIPART)
    structure = imap_mime.bodystructure(root, extensible=False)
    assert structure.startswith(b'(("TEXT" "PLAIN" ("charset" "utf-8") NIL NIL "7BIT" 10 0)')
    assert structure.endswith(
        b'"TEXT" "HTML" NIL NIL NIL "7BIT" 16 0) "ALTERNATIVE" ("boundary" "XX"))'
    )


def test_boundary_with_no_close_keeps_the_last_part() -> None:
    raw = b'Content-Type: multipart/mixed; boundary="B"\r\n\r\n--B\r\n\r\nlast\r\n'
    root = imap_mime.parse(raw)
    assert len(root.children) == 1
    assert root.children[0].body == b"last\r\n"


def test_fetch_sections_headers_text_and_partial() -> None:
    view = imap_fetch.View(_item(MULTIPART))
    header = imap_fetch.section_bytes(view, _section("BODY[HEADER]"))
    assert header.startswith(b"From: Ann")
    assert header.endswith(b"\r\n\r\n")
    fields = imap_fetch.section_bytes(view, _section("BODY[HEADER.FIELDS (SUBJECT)]"))
    assert fields == b"Subject: hello\r\n\r\n"
    not_fields = imap_fetch.section_bytes(view, _section("BODY[HEADER.FIELDS.NOT (SUBJECT DATE)]"))
    assert b"Subject" not in not_fields and b"Date" not in not_fields
    assert imap_fetch.section_bytes(view, _section("BODY[1]<0.5>")) == b"plain"


def test_fetch_plan_sets_seen_only_for_unpeeked_reads() -> None:
    peeked = imap_fetch.plan([Atom("BODY.PEEK[]")])
    assert peeked.sets_seen is False
    plain = imap_fetch.plan([Atom("BODY[]")])
    assert plain.sets_seen is True
    assert imap_fetch.plan([Atom("ALL")]).items == [
        "FLAGS",
        "INTERNALDATE",
        "RFC822.SIZE",
        "ENVELOPE",
    ]


def test_unknown_fetch_item_is_refused() -> None:
    with pytest.raises(ProtocolError):
        imap_fetch.plan([Atom("NOPE")])


def test_envelope_lists_the_parts_in_order() -> None:
    envelope = imap_fetch.envelope(MULTIPART)
    assert envelope.startswith(b'("Tue, 1 Feb 2026 10:00:00 +0000" "hello" ((')
    assert b'"Ann" NIL "ann" "example.com"' in envelope


def test_search_flags_text_sizes_and_dates() -> None:
    raw = b"From: ann@example.com\r\nSubject: Invoice 7\r\n\r\nPlease pay soon.\r\n"
    items = [_item(raw, uid=4, flags=["\\Seen"]), _item(b"Subject: other\r\n\r\nbody\r\n", uid=9)]
    ctx = imap_search.Context(largest_seq=2, largest_uid=9)
    matcher = imap_search.Matcher(ctx)
    tree = imap_search.parse([Atom("SEEN")], ctx, uid_mode=False)
    assert [seq for seq, _ in matcher.run(tree, items)] == [1]
    tree = imap_search.parse([Atom("SUBJECT"), "invoice"], ctx, uid_mode=False)
    assert [seq for seq, _ in matcher.run(tree, items)] == [1]
    tree = imap_search.parse([Atom("TEXT"), "PAY SOON"], ctx, uid_mode=False)
    assert [seq for seq, _ in matcher.run(tree, items)] == [1]
    tree = imap_search.parse([Atom("SINCE"), "1-Feb-2026"], ctx, uid_mode=False)
    assert len(matcher.run(tree, items)) == 2
    tree = imap_search.parse([Atom("UID"), "9:*"], ctx, uid_mode=True)
    assert [item.uid for _, item in matcher.run(tree, items)] == [9]


def test_search_or_not_and_sequence_sets() -> None:
    items = [_item(b"Subject: a\r\n\r\n", uid=1), _item(b"Subject: b\r\n\r\n", uid=2)]
    ctx = imap_search.Context(largest_seq=2, largest_uid=2)
    matcher = imap_search.Matcher(ctx)
    tree = imap_search.parse([Atom("OR"), Atom("SUBJECT"), "a", Atom("NOT"), Atom("2")], ctx, False)
    assert [seq for seq, _ in matcher.run(tree, items)] == [1]


def test_search_rejects_unknown_keys_and_bad_dates() -> None:
    ctx = imap_search.Context(largest_seq=0, largest_uid=0)
    with pytest.raises(ProtocolError):
        imap_search.parse([Atom("WHATEVER")], ctx, False)
    with pytest.raises(ProtocolError):
        imap_search.parse([Atom("SINCE"), "yesterday"], ctx, False)


def _section(token: str) -> imap_fetch.Section:
    item = imap_fetch.plan([Atom(token)]).items[0]
    assert isinstance(item, imap_fetch.Section), token
    return item
