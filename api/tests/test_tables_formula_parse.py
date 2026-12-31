"""The formula reader: what parses, where a mistake is reported, and the limits it checks itself."""

from decimal import Decimal

import pytest

from app.tables.formula_parse import (
    MAX_DEPTH,
    MAX_LENGTH,
    Call,
    Flag,
    FormulaError,
    Negate,
    Num,
    Pair,
    Ref,
    Text,
    depth_of,
    parse,
)


def failure(text: str) -> str:
    with pytest.raises(FormulaError) as error:
        parse(text)
    return str(error.value)


def test_numbers_texts_and_words_are_literals() -> None:
    assert parse("12.5") == Num(Decimal("12.5"), 1)
    assert parse('"a \\" b \\\\ c"') == Text('a " b \\ c', 1)
    assert parse("tRuE") == Flag(True, 1)


def test_braces_hold_a_title_and_a_brace_is_escaped_with_a_backslash() -> None:
    assert parse("{Total \\} 2}") == Ref("Total } 2", 1, (0, 12))
    assert parse("{a\\\\b}") == Ref("a\\b", 1, (0, 6))
    assert parse("{a\\b}") == Ref("a\\b", 1, (0, 5))


def test_multiplication_binds_tighter_than_addition_and_minus_tighter_still() -> None:
    tree = parse("1 + 2 * -3")
    assert isinstance(tree, Pair) and tree.op == "+"
    assert isinstance(tree.right, Pair) and tree.right.op == "*"
    assert isinstance(tree.right.right, Negate)


def test_comparison_is_the_weakest_and_ampersand_is_between_it_and_sums() -> None:
    tree = parse('"a" & "b" = "ab"')
    assert isinstance(tree, Pair) and tree.op == "="
    assert isinstance(tree.left, Pair) and tree.left.op == "&"


def test_function_names_work_in_any_letter_case() -> None:
    tree = parse("abs(-1)")
    assert isinstance(tree, Call) and tree.name == "ABS"


def test_an_unclosed_bracket_names_the_place() -> None:
    assert failure("(1 + 2") == "Position 7: a ) is missing."


def test_a_formula_that_ends_too_early_names_the_place() -> None:
    assert failure("1 +") == "Position 4: the formula ends too early."


def test_a_bare_word_is_not_a_column() -> None:
    assert (
        failure("Amount + 1") == "Position 1: Amount is not a column. Put column names in braces."
    )


def test_an_unknown_function_is_named() -> None:
    assert failure("FOO(1)") == "Position 1: there is no function called FOO."


def test_a_function_with_the_wrong_number_of_values_is_named() -> None:
    assert failure("ROUND(1)") == "Position 1: ROUND takes 2 values."
    assert failure("NOT()") == "Position 1: NOT takes 1 value."
    assert failure("AND()") == "Position 1: AND takes 1 to 20 values."


def test_an_empty_brace_and_an_open_brace_are_named() -> None:
    assert failure("{ }") == "Position 1: a column name is empty."
    assert failure("{abc") == "Position 1: a column name is not closed. Add a } after it."


def test_an_open_text_and_a_bad_escape_are_named() -> None:
    assert failure('"abc') == 'Position 1: a text is not closed. Add a " after it.'
    assert failure('"a\\x"') == 'Position 3: use \\" or \\\\ inside a text.'


def test_a_character_no_formula_uses_is_named() -> None:
    assert failure("1 ? 2") == "Position 3: a ? is not allowed here."


def test_an_extra_part_after_the_formula_is_named() -> None:
    assert failure("1 2") == "Position 3: a 2 is not expected here."
    assert failure("(1))") == "Position 4: a ) is not expected here."


def test_a_missing_operand_is_named() -> None:
    assert failure("1 + )") == "Position 5: a ) is not expected here."


def test_empty_text_is_refused() -> None:
    assert failure("   ") == "Write a formula."


def test_a_formula_longer_than_the_limit_is_refused_before_it_is_read() -> None:
    assert failure("1+" * (MAX_LENGTH // 2) + "1") == (
        f"A formula holds at most {MAX_LENGTH} characters."
    )


def test_a_number_with_too_many_digits_is_refused_at_its_place() -> None:
    assert failure("1" * 16) == (
        "Position 1: Use at most 15 digits before the point and 6 after it."
    )


def test_nesting_past_the_limit_is_refused_by_the_parser() -> None:
    deep = "(" * (MAX_DEPTH + 1) + "1" + ")" * (MAX_DEPTH + 1)
    assert (
        failure(deep)
        == f"Position {MAX_DEPTH + 1}: nest a formula at most {MAX_DEPTH} levels deep."
    )
    assert failure("-" * (MAX_DEPTH + 1) + "1").startswith("Position ")


def test_a_chain_of_sums_is_refused_past_the_depth_of_the_tree() -> None:
    chain = "+".join(["1"] * (MAX_DEPTH + 1))
    assert failure(chain).endswith(f"nest a formula at most {MAX_DEPTH} levels deep.")
    assert depth_of(parse("+".join(["1"] * MAX_DEPTH))) == MAX_DEPTH


def test_a_column_or_a_number_is_one_level_deep() -> None:
    assert depth_of(Ref("x", 1, (0, 3))) == 1
    assert depth_of(Num(Decimal("1"), 1)) == 1
