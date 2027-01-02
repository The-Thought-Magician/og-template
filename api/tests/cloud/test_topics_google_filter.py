"""Pub/Sub subscription filters, read and checked with no database."""

import pytest

from app.cloud.topics import google_filter as flt


def test_an_empty_filter_takes_every_message() -> None:
    assert flt.matches("", {})
    assert flt.matches("   ", {"a": "b"})


def test_presence_equality_and_inequality() -> None:
    attrs = {"name": "com", "iana.org/language_tag": "en"}
    assert flt.matches("attributes:name", attrs)
    assert flt.matches('attributes:"iana.org/language_tag"', attrs)
    assert not flt.matches("attributes:missing", attrs)
    assert flt.matches('attributes.name = "com"', attrs)
    assert not flt.matches('attributes.name = "org"', attrs)
    assert flt.matches('attributes.name != "org"', attrs)
    assert not flt.matches('attributes.name != "com"', attrs)
    # A comparison on a missing key is false, and so is its inequality.
    assert not flt.matches('attributes.other != "x"', attrs)
    assert not flt.matches('attributes.other = "x"', attrs)


def test_prefix_and_negation() -> None:
    attrs = {"name": "com"}
    assert flt.matches('hasPrefix(attributes.name, "co")', attrs)
    assert not flt.matches('hasPrefix(attributes.name, "net")', {})
    assert flt.matches("NOT attributes:other", attrs)
    assert not flt.matches("NOT attributes:name", attrs)
    assert flt.matches("-attributes:other", attrs)
    assert not flt.matches("-attributes:name", attrs)


def test_and_binds_tighter_than_or() -> None:
    # a AND b OR c is (a AND b) OR c.
    assert flt.matches("attributes:a AND attributes:b OR attributes:c", {"c": "1"})
    assert not flt.matches("attributes:a AND attributes:b OR attributes:c", {"a": "1"})
    assert flt.matches("attributes:a AND (attributes:b OR attributes:c)", {"a": "1", "c": "1"})
    assert not flt.matches("attributes:a AND (attributes:b OR attributes:c)", {"c": "1"})


def test_escapes_in_strings_are_decoded() -> None:
    assert flt.matches('attributes.k = "\\u00e9"', {"k": "\u00e9"})
    assert flt.matches('attributes.k = "a\\"b"', {"k": 'a"b'})


@pytest.mark.parametrize(
    "text",
    [
        "#",
        "attributes",
        "attributes.k",
        "attributes.k = 5",
        "attributes:",
        "attributes:a attributes:b",
        "(attributes:a",
        "hasPrefix attributes.k",
        'hasPrefix(attributes k, "x")',
        'attributes.k < "x"',
        "()",
        'attributes.k = "\\x"',
        "attributes:k = ",
    ],
)
def test_a_filter_outside_the_language_is_refused(text: str) -> None:
    with pytest.raises(flt.FilterError):
        flt.check(text)


def test_a_filter_nested_too_deeply_is_refused() -> None:
    with pytest.raises(flt.FilterError, match="nested too deeply"):
        flt.check("NOT " * (flt.MAX_DEPTH + 2) + "attributes:a")


def test_check_accepts_a_valid_filter() -> None:
    flt.check('attributes:a AND NOT hasPrefix(attributes.b, "x")')
