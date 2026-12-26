from email import message_from_bytes, policy
from email.header import decode_header, make_header
from email.message import EmailMessage

import pytest

from app.forwarded import addressed_to, rewrite, summary

OUR = "hello@mine.example"
OURS = frozenset({OUR, "support@mine.example"})


def parsed(raw: bytes) -> EmailMessage:
    message = message_from_bytes(raw, policy=policy.default)
    assert isinstance(message, EmailMessage)
    return message


def forwarded(raw: bytes) -> EmailMessage:
    result = rewrite(raw, OUR, OURS)
    assert result is not None
    return parsed(result)


PLAIN = (
    b"Return-Path: <ann@example.com>\r\n"
    b"Received: from a by b\r\n\tfor <hello@mine.example>\r\n"
    b"ARC-Seal: i=1\r\n"
    b"Authentication-Results: mx; dkim=pass\r\n"
    b"DKIM-Signature: v=1; a=rsa-sha256;\r\n b=abc\r\n"
    b"Sender: list@example.com\r\n"
    b"Resent-From: x@example.com\r\n"
    b"Resend-Idempotency-Key: abc\r\n"
    b"Bcc: hidden@example.com\r\n"
    b"From: Ann Lee <ann@example.com>\r\n"
    b"To: hello@mine.example, other@example.com\r\n"
    b"Cc: cc@example.com\r\n"
    b"Subject: Hi there\r\n"
    b"Date: Sat, 26 Dec 2026 10:00:00 +0000\r\n"
    b"Message-ID: <1@example.com>\r\n"
    b"\r\n"
    b"From here on\r\n.\r\nbody\r\n"
)


def test_plain_mail_keeps_its_parts_and_loses_the_misleading_headers() -> None:
    result = rewrite(PLAIN, OUR, OURS)
    assert result == (
        b'From: "Ann Lee via hello@mine.example" <hello@mine.example>\r\n'
        b"Reply-To: Ann Lee <ann@example.com>\r\n"
        b"X-Forwarded-By: hello@mine.example\r\n"
        b"To: hello@mine.example, other@example.com\r\n"
        b"Cc: cc@example.com\r\n"
        b"Subject: Hi there\r\n"
        b"Date: Sat, 26 Dec 2026 10:00:00 +0000\r\n"
        b"Message-ID: <1@example.com>\r\n"
        b"\r\n"
        b"From here on\r\n.\r\nbody\r\n"
    )


def test_html_with_an_attachment_survives() -> None:
    original = EmailMessage()
    original["From"] = "ann@example.com"
    original["To"] = OUR
    original["Subject"] = "Report"
    original.set_content("See the file.")
    original.add_alternative("<p>See the <b>file</b>.</p>", subtype="html")
    original.add_attachment(
        bytes(range(256)), maintype="application", subtype="octet-stream", filename="data.bin"
    )
    raw = original.as_bytes(policy=policy.SMTP)
    result = rewrite(raw, OUR, OURS)
    assert result is not None
    assert result.split(b"\r\n\r\n", 1)[1] == raw.split(b"\r\n\r\n", 1)[1]
    message = forwarded(raw)
    assert message["From"] == f'"ann@example.com via {OUR}" <{OUR}>'
    assert message["Reply-To"] == "ann@example.com"
    [attached] = message.iter_attachments()
    assert attached.get_content() == bytes(range(256))


def test_utf8_subject_and_name() -> None:
    raw = ("From: =?utf-8?b?Wm/Dqw==?= <zoe@example.com>\nSubject: Héllo ✓\n\nGrüße\n").encode()
    message = forwarded(raw)
    assert message["From"].addresses[0].display_name == f"Zoë via {OUR}"
    assert message["From"].addresses[0].addr_spec == OUR
    assert message["Reply-To"].addresses[0].display_name == "Zoë"
    result = rewrite(raw, OUR, OURS)
    assert result is not None
    assert "Subject: Héllo ✓\r\n".encode() in result
    assert result.endswith("\r\n\r\nGrüße\r\n".encode())
    assert summary(raw) == ("Zoë <zoe@example.com>", "Héllo ✓")


def test_the_original_reply_to_stays() -> None:
    message = forwarded(b"From: a@example.com\r\nReply-To: b@example.com\r\n\r\nx")
    assert message.get_all("Reply-To") == ["b@example.com"]


def test_missing_from() -> None:
    message = forwarded(b"Subject: none\r\n\r\nx")
    assert message["From"].addresses[0].display_name == f"Unknown sender via {OUR}"
    assert message["Reply-To"] is None


@pytest.mark.parametrize(
    "value",
    [
        b"<<<broken",
        b"=?nope?q?abc?= <not an address>",
        b"a@example.com b@example.com",
        "Ünï <jö@example.com>".encode(),
        b"\xff\xfe <a@example.com",
        b"x\x00y",
    ],
)
def test_a_broken_from_is_still_forwarded(value: bytes) -> None:
    message = forwarded(b"From: " + value + b"\r\n\r\nx")
    assert [a.addr_spec for a in message["From"].addresses] == [OUR]
    assert message["X-Forwarded-By"] == OUR


def test_broken_header_line_starts_the_body() -> None:
    result = rewrite(b"From: a@example.com\r\nnot a header\r\nBcc: b@example.com\r\n", OUR, OURS)
    assert result is not None
    assert result.endswith(b"\r\n\r\nnot a header\r\nBcc: b@example.com\r\n")


def test_mbox_line_and_a_message_of_headers_only() -> None:
    result = rewrite(b"From a@b Sat Dec 26\nFrom: a@example.com\nSubject: x", OUR, OURS)
    assert result is not None
    assert result.startswith(b"From: ")
    assert result.endswith(b"Subject: x\r\n\r\n")


def test_header_injection_cannot_add_recipients_or_headers_of_our_own() -> None:
    raw = (
        b"From: =?utf-8?q?Eve=0D=0ABcc:_x@example.com?= <eve@example.com>\r\n"
        b"Subject: a\rBcc: y@example.com\nDKIM-Signature: z\r\n\r\nbody"
    )
    message = forwarded(raw)
    assert message["Bcc"] is None
    assert message["DKIM-Signature"] is None
    assert "\n" not in message["From"].addresses[0].display_name


def test_very_long_and_folded_headers_fit_in_smtp_lines() -> None:
    words = b"word " * 600
    solid = b"x" * 2500
    raw = (
        b"From: " + b"n" * 3000 + b" <a@example.com>\r\nSubject: " + words + b"\r\n"
        b"X-Solid: " + solid + b"\r\nX-Folded: one\r\n two\r\n\r\nbody"
    )
    result = rewrite(raw, OUR, OURS)
    assert result is not None
    assert max(len(line) for line in result.split(b"\r\n")) <= 998
    assert b"X-Folded: one\r\n two\r\n" in result
    message = parsed(result)
    assert message["Subject"].strip() == words.decode().strip()
    assert message["X-Solid"].replace(" ", "") == solid.decode()


@pytest.mark.parametrize(
    "header",
    [
        b"X-Forwarded-By: hello@mine.example",
        b"x-forwarded-by:  Support@Mine.Example ",
        b"Return-Path: <>",
        b"From: Me <HELLO@mine.example>",
        b"From: a@example.com, support@mine.example",
    ],
)
def test_loops_are_not_forwarded(header: bytes) -> None:
    assert rewrite(header + b"\r\n\r\nx", OUR, OURS) is None


def test_someone_elses_forward_header_is_fine() -> None:
    assert rewrite(b"X-Forwarded-By: a@other.example\r\n\r\nx", OUR, OURS) is not None


def test_addressed_to_finds_our_address() -> None:
    assert addressed_to(["x@example.com", "Help <Support@Mine.Example>"], OURS) == (
        "support@mine.example"
    )
    assert addressed_to(["x@example.com"], OURS) is None


def test_summary_of_nothing_readable_has_no_nul() -> None:
    assert summary(b"From: =?nope?q?a?=\r\nSubject: a\x00b\r\n\r\n") == ("=?nope?q?a?=", "ab")
    assert summary(b"") == ("", "")


def test_a_long_name_that_needs_encoding_is_folded_once() -> None:
    name = "😀" * 300
    result = rewrite(f"From: {name} <a@example.com>\r\n\r\nx".encode(), OUR, OURS)
    assert result is not None
    assert max(len(line) for line in result.split(b"\r\n")) <= 998
    # Python 3.14's newer parser puts spaces between the folded parts of a name, so it is not used.
    message = message_from_bytes(result, policy=policy.compat32)
    names = [
        str(make_header(decode_header(message[header].rpartition(" <")[0])))
        for header in ("From", "Reply-To")
    ]
    assert names == ["😀" * 200 + f" via {OUR}", "😀" * 200]


def test_an_address_that_is_not_ascii_is_not_used_to_reply() -> None:
    message = forwarded("From: Jo <jö@example.com>\r\n\r\nx".encode())
    assert message["Reply-To"] is None
