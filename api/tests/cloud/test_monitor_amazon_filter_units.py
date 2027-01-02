"""Amazon's CloudWatch filter patterns without the database: plain words with their quotes, ORs,
exclusions and wildcards, JSON paths and their values, and space-delimited fields with a `...` at
either end. Each form that a pattern can be refused for is refused here, and each form that is read
gives the answer CloudWatch gives. No cloud is called."""

import pytest

from app.cloud.monitor import amazon_filter
from app.cloud.monitor.common import Problem


def refuses(pattern: str, fragment: str) -> None:
    with pytest.raises(Problem, match=fragment) as raised:
        amazon_filter.compile_pattern(pattern)
    assert raised.value.kind == "invalid"


def test_plain_words_are_and_ed_and_a_quoted_phrase_is_one_word() -> None:
    test = amazon_filter.compile_pattern('error "two words"')
    assert test("an error in two words") is True
    assert test("an error in two  words") is False
    assert amazon_filter.compile_pattern("error")("no match") is False


def test_a_question_mark_word_is_an_or_and_a_dash_word_excludes() -> None:
    either = amazon_filter.compile_pattern("?warn ?error")
    assert either("error here") is True
    assert either("warn here") is True
    assert either("ok here") is False
    excluded = amazon_filter.compile_pattern("error -debug")
    assert excluded("error") is True
    assert excluded("error debug") is False


def test_a_lone_question_mark_or_dash_is_an_empty_word() -> None:
    refuses("?", "empty word")
    refuses("-", "empty word")


def test_an_empty_pattern_matches_every_message() -> None:
    assert amazon_filter.compile_pattern("   ")("anything") is True


def test_a_json_null_is_matched_and_a_missing_field_is_not() -> None:
    test = amazon_filter.compile_pattern("{ $.a = null }")
    assert test('{"a": null}') is True
    assert test('{"a": 1}') is False
    assert test("{}") is False


def test_a_json_value_that_is_not_a_number_is_refused() -> None:
    refuses("{ $.a = abc }", "cannot read")


def test_a_json_index_past_the_end_of_a_list_is_not_there() -> None:
    test = amazon_filter.compile_pattern("{ $.list[5] = 1 }")
    assert test('{"list": [1]}') is False
    assert test('{"list": [1, 1, 1, 1, 1, 1]}') is True


def test_a_json_wildcard_matches_text_in_order() -> None:
    assert amazon_filter.compile_pattern('{ $.a = "x*y" }')('{"a": "zz"}') is False
    assert amazon_filter.compile_pattern('{ $.a = "x*y" }')('{"a": "xy"}') is True
    assert amazon_filter.compile_pattern('{ $.a = "ab*bc" }')('{"a": "abc"}') is False
    assert amazon_filter.compile_pattern('{ $.a = "ab*bc" }')('{"a": "abbc"}') is True
    middle = amazon_filter.compile_pattern('{ $.a = "a*b*c" }')
    assert middle('{"a": "axbyc"}') is True
    assert middle('{"a": "ac"}') is False
    assert middle('{"a": "axyc"}') is False


def test_a_json_text_compared_with_a_number_is_only_not_equal() -> None:
    assert amazon_filter.compile_pattern('{ $.a != "x" }')('{"a": 1}') is True
    assert amazon_filter.compile_pattern('{ $.a = "x" }')('{"a": 1}') is False


def test_a_json_path_must_be_a_path() -> None:
    refuses("{ $ = 1 }", "path is empty")
    refuses("{ $.a? = 1 }", "step it cannot read")


def test_a_space_delimited_pattern_reads_quoted_and_bracketed_fields() -> None:
    test = amazon_filter.compile_pattern("[ip, user, request, status = 500]")
    assert test('1.2.3.4 bob "GET /x HTTP" 500') is True
    assert test('1.2.3.4 bob "GET /x HTTP" 200') is False
    bracketed = amazon_filter.compile_pattern("[when, status = 500]")
    assert bracketed("[10/Oct/2000] 500") is True
    unclosed = amazon_filter.compile_pattern('[text = "open"]')
    assert unclosed('"open') is True


def test_a_space_delimited_pattern_needs_the_same_number_of_fields() -> None:
    test = amazon_filter.compile_pattern("[a, b]")
    assert test("one two") is True
    assert test("one two three") is False


def test_a_wildcard_at_the_start_or_end_takes_the_last_or_first_fields() -> None:
    start = amazon_filter.compile_pattern("[..., status = 500]")
    assert start("a b 500") is True
    assert start("500 a b") is False
    assert start("a") is False
    end = amazon_filter.compile_pattern("[status = 500, ...]")
    assert end("500 a b") is True
    assert end("a 500 b") is False


def test_a_numeric_field_that_is_not_a_number_only_matches_not_equal() -> None:
    assert amazon_filter.compile_pattern("[a, status > 10]")("x abc") is False
    assert amazon_filter.compile_pattern("[a, status != 10]")("x abc") is True


def test_a_space_delimited_pattern_with_a_leading_wildcard_needs_fields() -> None:
    start = amazon_filter.compile_pattern("[..., status = 500]")
    assert start("") is False
