"""Header reading and canonicalisation in app/mailserver/message.py."""

from app.mailserver import message

RAW = (
    b"From: Ann <ann@Example.COM>\r\n"
    b"Subject: a long\r\n subject\r\n"
    b"Received: one\r\n"
    b"Received: two\r\n"
    b"\r\n"
    b"Body  line \r\n\r\n\r\n"
)


def test_split_gives_head_and_body() -> None:
    head, body = message.split(RAW)
    assert head.endswith(b"two\r\n")
    assert body == b"Body  line \r\n\r\n\r\n"


def test_split_without_blank_line_is_all_head() -> None:
    head, body = message.split(b"From: a@b.c")
    assert head == b"From: a@b.c\r\n"
    assert body == b""


def test_split_with_leading_blank_line_has_no_head() -> None:
    assert message.split(b"\r\nbody") == (b"", b"body")


def test_fields_join_folded_lines_and_keep_order() -> None:
    names = [field.name for field in message.fields(RAW)]
    assert names == ["from", "subject", "received", "received"]


def test_values_unfold_and_decode() -> None:
    assert message.values(RAW, "Subject") == ["a long subject"]
    assert message.values(RAW, "Missing") == []


def test_from_domain_is_lower_case_and_needs_one_from() -> None:
    assert message.from_domain(RAW) == "example.com"
    assert message.from_domain(b"From: a@x.com\r\nFrom: b@y.com\r\n\r\n") is None
    assert message.from_domain(b"Subject: none\r\n\r\n") is None


def test_relaxed_field_collapses_blanks_and_lowers_name() -> None:
    field = message.Field("subject", b"SUBJECT:  a \t b\r\n  c\r\n")
    assert message.relaxed_field(field) == b"subject:a b c\r\n"


def test_simple_field_keeps_bytes() -> None:
    field = message.Field("subject", b"Subject:  x  ")
    assert message.simple_field(field) == b"Subject:  x  \r\n"


def test_relaxed_body_trims_lines_and_trailing_empty_lines() -> None:
    assert message.relaxed_body(b"a  b \r\n\r\n\r\n") == b"a b\r\n"
    assert message.relaxed_body(b"\r\n\r\n") == b""


def test_simple_body_keeps_one_ending() -> None:
    assert message.simple_body(b"x\r\n\r\n") == b"x\r\n"
    assert message.simple_body(b"") == b"\r\n"


def test_prepend_and_refuse_a_line_without_crlf() -> None:
    assert message.prepend(b"A: 1\r\n\r\n", b"B: 2\r\n") == b"B: 2\r\nA: 1\r\n\r\n"
    try:
        message.prepend(b"", b"B: 2")
    except ValueError:
        pass
    else:
        raise AssertionError("a line without CRLF must be refused")


def test_received_count_counts_received_fields() -> None:
    assert message.received_count(RAW) == 2
