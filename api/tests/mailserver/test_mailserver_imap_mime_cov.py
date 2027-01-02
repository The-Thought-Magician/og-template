"""MIME part reading paths the other IMAP tests do not reach: a message with too many parts, a
Content-Type with no subtype, parameters with no value or no name, a part path that runs past the
parts, BODYSTRUCTURE of a multipart with and without extension fields, BODYSTRUCTURE of a leaf that
is not text (no line count), and boundary lines that only look like the delimiter."""

from app.mailserver import imap_mime

HEADERS = b"From: ann@example.com\r\nSubject: parts\r\n"


def _multipart(boundary: bytes, parts: list[bytes]) -> bytes:
    out = HEADERS + b"Content-Type: multipart/mixed; boundary=" + boundary + b"\r\n\r\n"
    for part in parts:
        out += b"--" + boundary + b"\r\n" + part + b"\r\n"
    return out + b"--" + boundary + b"--\r\n"


def test_message_with_too_many_parts_is_refused() -> None:
    parts = [b"Content-Type: text/plain\r\n\r\np%d" % number for number in range(501)]
    raw = _multipart(b"b", parts)
    try:
        imap_mime.parse(raw)
    except ValueError as error:
        assert str(error) == "the message has too many parts"
    else:
        raise AssertionError("a message with 501 parts was read")


def test_content_type_without_a_subtype_is_plain_text() -> None:
    assert imap_mime.content_type(b"Content-Type: text\r\n\r\n") == ("text", "plain", {})


def test_content_type_parameters_without_a_value_or_name_are_skipped() -> None:
    head = b'Content-Type: text/plain; charset; =x; name="a.txt"\r\n\r\n'
    assert imap_mime.content_type(head) == ("text", "plain", {"name": "a.txt"})


def test_part_path_past_the_parts_is_none() -> None:
    parts = [b"Content-Type: text/plain\r\n\r\none", b"Content-Type: text/plain\r\n\r\ntwo"]
    root = imap_mime.parse(_multipart(b"b", parts))
    assert imap_mime.find(root, [5, 1]) is None
    assert imap_mime.find(root, [2]) is not None


def test_part_path_into_a_single_part_only_has_part_one() -> None:
    leaf = imap_mime.parse(b"Content-Type: text/plain\r\n\r\none\r\n")
    assert imap_mime.find(leaf, [1]) is leaf
    assert imap_mime.find(leaf, [2]) is None


def test_bodystructure_of_a_multipart_has_extension_fields_only_when_asked() -> None:
    parts = [b"Content-Type: text/plain\r\n\r\none", b"Content-Type: text/plain\r\n\r\ntwo"]
    root = imap_mime.parse(_multipart(b"b", parts))
    extended = imap_mime.bodystructure(root)
    plain = imap_mime.bodystructure(root, extensible=False)
    assert extended.endswith(b'"MIXED" ("boundary" "b") NIL NIL NIL)')
    assert plain.endswith(b'"MIXED" ("boundary" "b"))')


def test_bodystructure_of_a_text_leaf_has_its_line_count() -> None:
    leaf = imap_mime.parse(b"Content-Type: text/plain; charset=utf-8\r\n\r\none\r\n")
    assert imap_mime.bodystructure(leaf, extensible=False) == (
        b'("TEXT" "PLAIN" ("charset" "utf-8") NIL NIL "7BIT" 5 1)'
    )
    assert imap_mime.bodystructure(leaf).endswith(b'"7BIT" 5 1 NIL NIL NIL NIL)')


def test_bodystructure_of_a_binary_leaf_has_no_line_count() -> None:
    leaf = imap_mime.parse(
        b"Content-Type: image/png\r\nContent-Transfer-Encoding: base64\r\n\r\nQUJD\r\n"
    )
    assert imap_mime.bodystructure(leaf, extensible=False) == (
        b'("IMAGE" "PNG" NIL NIL NIL "BASE64" 6)'
    )


def test_boundary_that_only_starts_like_the_delimiter_is_not_a_part() -> None:
    raw = (
        HEADERS
        + b"Content-Type: multipart/mixed; boundary=b\r\n\r\n"
        + b"--b\r\nContent-Type: text/plain\r\n\r\none\r\n"
        + b"--bogus\r\n"
        + b"--b\r\nContent-Type: text/plain\r\n\r\ntwo\r\n"
        + b"--b--\r\n"
    )
    root = imap_mime.parse(raw)
    assert [child.body for child in root.children] == [b"one\r\n--bogus", b"two"]


def test_delimiter_at_the_very_end_without_a_line_break_ends_the_parts() -> None:
    raw = (
        HEADERS
        + b"Content-Type: multipart/mixed; boundary=b\r\n\r\n"
        + b"--b\r\nContent-Type: text/plain\r\n\r\none\r\n--b"
    )
    root = imap_mime.parse(raw)
    assert len(root.children) == 1
    assert root.children[0].body.startswith(b"one")


def test_part_without_a_content_type_is_plain_text() -> None:
    part = imap_mime.parse(b"From: ann@example.com\r\n\r\nhello\r\n")
    assert imap_mime.bodystructure(part, extensible=False) == (
        b'("TEXT" "PLAIN" NIL NIL NIL "7BIT" 7 1)'
    )


def test_multipart_without_any_delimiter_has_no_parts() -> None:
    raw = HEADERS + b"Content-Type: multipart/mixed; boundary=b\r\n\r\njust text\r\n"
    assert imap_mime.parse(raw).children == []


def test_part_kind_is_its_main_and_sub_type() -> None:
    root = imap_mime.parse(_multipart(b"b", [b"Content-Type: text/html\r\n\r\n<p>"]))
    assert root.kind == ("multipart", "mixed")
    assert root.children[0].kind == ("text", "html")
