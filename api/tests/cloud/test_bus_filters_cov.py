"""SQL filter edge cases: numbers out of range, kinds that do not compare, IN and LIKE with unknown
values, OR with unknown, and the names a filter may not leave unfinished."""

from __future__ import annotations

import pytest

from app.cloud.bus.filters import Bag, FilterError, evaluate, matches, parse, parse_action


def value_of(text: str, user: dict | None = None) -> object:
    """The value of an expression, read from the one assignment of an action that holds it."""
    [(_, expression)] = parse_action(f"SET v = {text}")
    return evaluate(expression, Bag(user=user or {}))


def fits(text: str, user: dict | None = None) -> bool:
    return matches(parse(text), Bag(user=user or {}))


def test_a_unary_plus_leaves_the_number_as_it_is() -> None:
    assert fits("+size = 4", user={"size": 4})


def test_a_function_given_two_arguments_is_refused() -> None:
    with pytest.raises(FilterError):
        parse("property('a', 'b') = 1")


def test_an_exists_with_no_name_is_refused() -> None:
    with pytest.raises(FilterError):
        parse("EXISTS(")


def test_a_scope_with_no_name_after_its_dot_is_refused() -> None:
    with pytest.raises(FilterError):
        parse("sys.")


def test_an_integer_that_overflows_is_unknown() -> None:
    assert value_of("9223372036854775807 + 1") is None


def test_a_negated_text_is_unknown() -> None:
    assert value_of("-color", user={"color": "red"}) is None


def test_subtraction_of_integers_gives_the_difference() -> None:
    assert fits("size - 1 = 3", user={"size": 4})


def test_division_of_a_float_keeps_the_fraction() -> None:
    assert value_of("size / 2", user={"size": 3.0}) == 1.5


def test_booleans_compare_for_equality_and_inequality() -> None:
    assert fits("flag = TRUE", user={"flag": True})
    assert fits("flag <> TRUE", user={"flag": False})


def test_booleans_do_not_order_and_a_number_does_not_equal_text() -> None:
    assert value_of("flag > TRUE", user={"flag": True}) is None
    assert not fits("size = 'x'", user={"size": 1})


def test_an_in_list_with_no_match_does_not_fit() -> None:
    assert value_of("size IN (1, 2)", user={"size": 3}) is False


def test_an_in_list_with_no_match_and_a_null_is_unknown() -> None:
    assert value_of("size IN (1, NULL)", user={"size": 3}) is None


def test_a_like_with_a_missing_value_or_pattern_is_unknown() -> None:
    assert value_of("color LIKE 'r%'") is None
    assert value_of("color LIKE NULL", user={"color": "red"}) is None


def test_a_like_on_a_number_is_unknown() -> None:
    assert value_of("size LIKE '1%'", user={"size": 1}) is None


def test_or_with_an_unknown_and_no_true_is_unknown() -> None:
    assert evaluate(parse("NULL OR FALSE"), Bag()) is None


def test_or_of_two_falses_is_false() -> None:
    assert evaluate(parse("FALSE OR FALSE"), Bag()) is False
