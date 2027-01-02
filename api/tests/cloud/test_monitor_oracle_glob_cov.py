"""Oracle's wildcard matcher for query texts: `*` matches any run of characters, every other
character matches itself, and the whole text must match. No cloud is called."""

import pytest

from app.cloud.monitor.oracle_glob import glob_match


@pytest.mark.parametrize(
    ("pattern", "text"),
    [
        ("host-1", "host-1"),
        ("host-*", "host-1"),
        ("*", ""),
        ("a*b", "axxb"),
        ("*a*b*c", "xaybzc"),
        ("aaa*", "aaa"),
        ("ab**", "ab"),
        ("*", "anything at all"),
    ],
)
def test_a_pattern_that_fits_the_whole_text_matches(pattern: str, text: str) -> None:
    assert glob_match(pattern, text)


@pytest.mark.parametrize(
    ("pattern", "text"),
    [
        ("abc", "abd"),
        ("abc", "ab"),
        ("ab", "abc"),
        ("a*b", "axxc"),
        ("*a*b*c", "xaybz"),
        ("a.c", "abc"),
    ],
)
def test_a_pattern_that_does_not_fit_the_whole_text_does_not_match(pattern: str, text: str) -> None:
    assert not glob_match(pattern, text)


def test_a_star_is_the_only_wildcard_and_other_characters_are_literal() -> None:
    assert glob_match("a.b", "a.b")
    assert not glob_match("a.b", "axb")
    assert glob_match("(x)*", "(x)yz")
