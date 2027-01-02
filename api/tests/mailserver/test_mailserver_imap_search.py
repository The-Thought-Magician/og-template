"""SEARCH criteria of IMAP: how they are read, and which messages of a folder they match.

The messages are built in memory, so no database is needed. Each test says in its name what must
hold.
"""

from datetime import UTC, datetime

import pytest

from app.mailserver import imap_search
from app.mailserver.imap_wire import Atom, ProtocolError
from app.mailserver.tables_mail import MailItem

RAW_ONE = (
    b"From: ann@example.com\r\n"
    b"To: bob@example.net\r\n"
    b"Subject: Invoice 7\r\n"
    b"Date: Sun, 1 Feb 2026 23:30:00 -0500\r\n"
    b"X-Tag: Blue\r\n"
    b"\r\n"
    b"Please pay soon.\r\n"
)
RAW_TWO = b"Subject: other\r\n\r\nbody text here\r\n"


def _item(raw: bytes, uid: int, flags: list[str], modseq: int, internal: datetime) -> MailItem:
    return MailItem(
        account_id=None,
        folder_id=None,
        uid=uid,
        modseq=modseq,
        flags=flags,
        internal_date=internal,
        size=len(raw),
        raw=raw,
    )


ITEMS = [
    _item(RAW_ONE, 4, ["\\Seen", "$Label"], 5, datetime(2026, 2, 1, 10, 0, tzinfo=UTC)),
    _item(RAW_TWO, 9, [], 20, datetime(2026, 2, 3, 10, 0, tzinfo=UTC)),
]


def _hits(tokens: list, items: list[MailItem] = ITEMS, uid_mode: bool = False) -> list[int]:
    """The sequence numbers of the messages that a SEARCH with these tokens finds."""
    ctx = imap_search.Context(largest_seq=len(items), largest_uid=max(item.uid for item in items))
    tree = imap_search.parse(tokens, ctx, uid_mode)
    return [seq for seq, _ in imap_search.Matcher(ctx).run(tree, items)]


def test_all_and_old_find_every_message_and_new_and_recent_find_none() -> None:
    assert _hits([Atom("ALL")]) == [1, 2]
    assert _hits([Atom("OLD")]) == [1, 2]
    assert _hits([Atom("NEW")]) == []
    assert _hits([Atom("RECENT")]) == []


@pytest.mark.parametrize(
    ("key", "found"),
    [
        ("SEEN", [1]),
        ("UNSEEN", [2]),
        ("ANSWERED", []),
        ("UNANSWERED", [1, 2]),
        ("DELETED", []),
        ("UNDELETED", [1, 2]),
        ("DRAFT", []),
        ("UNDRAFT", [1, 2]),
        ("FLAGGED", []),
        ("UNFLAGGED", [1, 2]),
    ],
)
def test_flag_keys_test_the_system_flag(key: str, found: list[int]) -> None:
    assert _hits([Atom(key)]) == found


def test_charset_name_before_the_criteria_is_skipped() -> None:
    assert _hits([Atom("CHARSET"), "UTF-8", Atom("SEEN")]) == [1]


def test_keyword_search_ignores_case_and_unkeyword_is_its_opposite() -> None:
    assert _hits([Atom("KEYWORD"), "$LABEL"]) == [1]
    assert _hits([Atom("UNKEYWORD"), "$label"]) == [2]


def test_body_search_ignores_headers_while_text_search_reads_them() -> None:
    assert _hits([Atom("BODY"), "PAY SOON"]) == [1]
    assert _hits([Atom("BODY"), "subject"]) == []
    assert _hits([Atom("TEXT"), "blue"]) == [1]
    assert _hits([Atom("BODY"), "blue"]) == []


def test_two_body_criteria_on_one_message_both_count() -> None:
    assert _hits([Atom("BODY"), "pay", Atom("TEXT"), "invoice"]) == [1]
    assert _hits([Atom("BODY"), "pay", Atom("TEXT"), "invoice", Atom("BODY"), "ashes"]) == []


def test_from_to_cc_bcc_and_subject_compare_the_header_text() -> None:
    assert _hits([Atom("FROM"), "ANN"]) == [1]
    assert _hits([Atom("TO"), "bob"]) == [1]
    assert _hits([Atom("CC"), "nobody"]) == []
    assert _hits([Atom("BCC"), ""]) == []
    assert _hits([Atom("SUBJECT"), "OTHER"]) == [2]


def test_header_field_matches_a_named_field_and_empty_text_only_needs_the_field() -> None:
    assert _hits([Atom("HEADER"), "X-Tag", "blue"]) == [1]
    assert _hits([Atom("HEADER"), "X-Tag", ""]) == [1]
    assert _hits([Atom("HEADER"), "X-Tag", "red"]) == []
    assert _hits([Atom("HEADER"), "Subject", "invoice", Atom("HEADER"), "X-Tag", "blue"]) == [1]


def test_internal_date_keys_compare_the_day_before_on_and_since() -> None:
    assert _hits([Atom("BEFORE"), "2-Feb-2026"]) == [1]
    assert _hits([Atom("ON"), "1-Feb-2026"]) == [1]
    assert _hits([Atom("SINCE"), "2-Feb-2026"]) == [2]


def test_sent_date_uses_the_day_written_in_the_date_header_whatever_its_zone() -> None:
    # RFC 3501 says SENTON and friends ignore time and timezone: 23:30 at -0500 is still 1 Feb.
    assert _hits([Atom("SENTON"), "1-Feb-2026"]) == [1]
    assert _hits([Atom("SENTBEFORE"), "2-Feb-2026"]) == [1]
    assert _hits([Atom("SENTSINCE"), "2-Feb-2026"]) == []


def test_sent_date_of_a_missing_or_unreadable_date_header_matches_nothing() -> None:
    no_date = _item(b"Subject: x\r\n\r\nbody\r\n", 1, [], 1, datetime(2026, 2, 1, tzinfo=UTC))
    bad_date = _item(
        b"Date: not a date\r\n\r\nbody\r\n", 2, [], 1, datetime(2026, 2, 1, tzinfo=UTC)
    )
    assert _hits([Atom("SENTSINCE"), "1-Jan-2000"], [no_date, bad_date]) == []


def test_larger_and_smaller_compare_the_size_in_bytes() -> None:
    size = ITEMS[1].size
    assert _hits([Atom("LARGER"), str(size)]) == [1]
    assert _hits([Atom("SMALLER"), str(size)]) == []


def test_modseq_key_compares_the_modification_sequence() -> None:
    assert _hits([Atom("MODSEQ"), Atom("10")]) == [2]


def test_modseq_key_followed_by_another_criterion_is_read_as_plain() -> None:
    # The bare number is the value, not an entry name: the SEEN after it still counts.
    assert _hits([Atom("MODSEQ"), Atom("5"), Atom("SEEN")]) == [1]


def test_modseq_key_with_an_entry_name_reads_the_value_after_it() -> None:
    assert _hits([Atom("MODSEQ"), "/flags/\\Seen", Atom("priv"), Atom("10")]) == [2]


def test_sequence_sets_use_the_largest_sequence_for_star_in_seq_mode() -> None:
    assert _hits([Atom("2:*")]) == [2]
    assert _hits([Atom("*")]) == [2]
    assert _hits([Atom("1:2")]) == [1, 2]


def test_sequence_sets_in_uid_mode_match_on_uid() -> None:
    assert _hits([Atom("1:5")], uid_mode=True) == [1]
    assert _hits([Atom("UID"), "9"], uid_mode=True) == [2]


def test_uid_key_with_a_bad_set_is_refused() -> None:
    with pytest.raises(ProtocolError, match="not valid"):
        _hits([Atom("UID"), "x"])


def test_sequence_zero_is_refused() -> None:
    with pytest.raises(ProtocolError, match="not valid"):
        _hits([Atom("0")])


def test_or_takes_two_criteria_and_a_parenthesised_list_takes_all_of_them() -> None:
    assert _hits([Atom("OR"), Atom("SEEN"), Atom("SUBJECT"), "other"]) == [1, 2]
    assert _hits([[Atom("SEEN"), Atom("SUBJECT"), "invoice"]]) == [1]
    assert _hits([[Atom("SEEN"), Atom("SUBJECT"), "other"]]) == []


def test_empty_parenthesised_list_matches_every_message() -> None:
    assert _hits([[]]) == [1, 2]


def test_not_negates_the_criterion_after_it() -> None:
    assert _hits([Atom("NOT"), Atom("SEEN")]) == [2]


def test_nesting_up_to_fifty_levels_is_read_and_deeper_is_refused() -> None:
    assert _hits([Atom("NOT")] * 50 + [Atom("SEEN")]) == [1]
    with pytest.raises(ProtocolError, match="nests too deep"):
        _hits([Atom("NOT")] * 51 + [Atom("SEEN")])


def test_search_with_no_criteria_is_refused() -> None:
    with pytest.raises(ProtocolError, match="at least one"):
        _hits([])
    with pytest.raises(ProtocolError, match="at least one"):
        _hits([Atom("CHARSET"), "UTF-8"])


def test_key_that_needs_a_criterion_after_it_is_refused_when_none_is_left() -> None:
    with pytest.raises(ProtocolError, match="ends too early"):
        _hits([Atom("NOT")])


def test_a_text_criterion_that_is_nil_or_a_list_is_refused() -> None:
    with pytest.raises(ProtocolError, match="needs a text"):
        _hits([Atom("SUBJECT"), None])


def test_a_size_that_is_not_a_number_is_refused() -> None:
    with pytest.raises(ProtocolError, match="needs a number"):
        _hits([Atom("LARGER"), "abc"])


def test_a_date_that_is_not_day_month_year_is_refused() -> None:
    with pytest.raises(ProtocolError, match="needs a date"):
        _hits([Atom("SINCE"), "yesterday"])


def test_a_key_that_is_not_in_the_protocol_is_refused() -> None:
    with pytest.raises(ProtocolError, match="is not known"):
        _hits([Atom("WHATEVER")])


def test_a_plain_string_where_a_criterion_belongs_is_refused() -> None:
    with pytest.raises(ProtocolError, match="where a criterion belongs"):
        _hits(["SEEN"])
